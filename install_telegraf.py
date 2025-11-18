import paramiko
from scp import SCPClient
import csv
import threading
from concurrent.futures import ThreadPoolExecutor
import os
import sys
import datetime
import argparse
import socket
import subprocess
import time
from tabulate import tabulate
from device_scanner import scan_devices

class DeviceStatus:
    def __init__(self, ip):
        self.ip = ip
        self.online = None
        self.ssh_connected = None
        self.file_copied = None
        self.script_executed = None
        self.execution_result = None
        self.error_message = ""
        self.start_time = None
        self.end_time = None
        self.execution_output = ""

class DeviceDeployer:
    def __init__(self, username='linaro', password='ZXcm_1@2#3', script_args='reboot', script_name='zxapp.sh'):
        self.username = username
        self.password = password
        self.script_name = script_name
        self.script_args = script_args
        self.device_statuses = {}  # ip -> DeviceStatus
        self.lock = threading.Lock()
        
    def is_valid_ip(self, ip):
        """验证IP地址格式是否正确"""
        try:
            socket.inet_aton(ip)
            return True
        except socket.error:
            return False
    
    def check_device_online(self, ip, timeout=2):
        """检查设备是否在线（使用ping）"""
        try:
            # Windows 和 Linux/macOS 的ping命令参数不同
            if os.name == 'nt':  # Windows
                command = ['ping', '-n', '1', '-w', str(timeout * 1000), ip]
            else:  # Linux/macOS
                command = ['ping', '-c', '1', '-W', str(timeout), ip]
            
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout+1)
            return result.returncode == 0
        except (subprocess.TimeoutExpired, Exception):
            return False
    
    def ssh_connect(self, ip, timeout=10):
        """建立SSH连接"""
        if not self.is_valid_ip(ip):
            return None, "IP地址格式错误"
            
        try:
            client = paramiko.SSHClient()
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            client.connect(ip, username=self.username, password=self.password, timeout=timeout)
            return client, "连接成功"
        except paramiko.AuthenticationException:
            return None, "认证失败（用户名或密码错误）"
        except paramiko.SSHException as e:
            return None, f"SSH连接错误: {str(e)}"
        except socket.timeout:
            return None, "连接超时"
        except Exception as e:
            return None, f"连接失败: {str(e)}"
    
    def copy_file(self, ssh_client, ip):
        """通过SCP拷贝文件到设备"""
        try:
            with SCPClient(ssh_client.get_transport()) as scp:
                # 确保目标目录存在
                ssh_client.exec_command(f'mkdir -p /home/{self.username}/')
                ssh_client.exec_command(f'sudo rm influxdata-archive_compat.key* -rf') # 清理旧的文件
                scp.put(self.script_name, f'/home/{self.username}/{self.script_name}')
                # 设置执行权限
                ssh_client.exec_command(f'chmod +x /home/{self.username}/{self.script_name}')
                return True, "文件拷贝成功"
        except Exception as e:
            return False, f"文件拷贝失败: {str(e)}"
    
    def execute_command(self, ssh_client, ip, command):
        """在设备上执行命令"""
        try:
            stdin, stdout, stderr = ssh_client.exec_command(command, get_pty=True, timeout=300)
            
            # 读取命令输出
            output_lines = []
            start_time = time.time()
            
            while True:
                # 设置超时防止无限等待
                if time.time() - start_time > 300:  # 5分钟超时
                    return False, "命令执行超时", "\n".join(output_lines)
                
                # 检查命令是否完成
                if stdout.channel.exit_status_ready():
                    break
                
                # 读取可用输出
                if stdout.channel.recv_ready():
                    line = stdout.channel.recv(1024).decode('utf-8', errors='ignore')
                    if line:
                        output_lines.append(line.strip())
                
                time.sleep(0.1)
            
            # 获取退出状态
            exit_status = stdout.channel.recv_exit_status()
            
            # 读取错误信息
            error_output = stderr.read().decode('utf-8', errors='ignore').strip()
            full_output = "\n".join(output_lines)
            
            if exit_status == 0:
                return True, "执行成功", full_output
            else:
                error_msg = f"执行失败，退出码: {exit_status}"
                if error_output:
                    error_msg += f", 错误: {error_output}"
                return False, error_msg, full_output
                
        except Exception as e:
            return False, f"执行错误: {str(e)}", ""
    
    def check_remote_file_exists(self, ssh_client, remote_path):
        """
        检查远程设备上文件是否已存在
        
        Args:
            ssh_client: SSH客户端连接
            remote_path: 远程文件路径
        
        Returns:
            bool: 文件是否存在
        """
        try:
            # 执行ls命令检查文件是否存在
            check_command = f"ls {remote_path}"
            stdin, stdout, stderr = ssh_client.exec_command(check_command)
            
            # 等待命令执行完成
            exit_status = stdout.channel.recv_exit_status()
            
            if exit_status == 0:
                # 文件存在，获取文件大小
                size_command = f"stat -c%s {remote_path}"
                stdin, stdout, stderr = ssh_client.exec_command(size_command)
                file_size = stdout.read().decode().strip()
                print(f"远程文件已存在: {remote_path} (大小: {file_size} 字节)")
                return True
            else:
                return False
                
        except Exception as e:
            print(f"检查远程文件时出错: {e}")
            return False
            
    def deploy_to_device(self, ip):
        """部署到单个设备的主函数"""
        status = DeviceStatus(ip)
        status.start_time = datetime.datetime.now()
        
        with self.lock:
            self.device_statuses[ip] = status
        
        print(f"\n🚀 开始部署到设备 {ip}")
        
        # 1. 检查设备是否在线
        status.online = self.check_device_online(ip)
        if not status.online:
            status.error_message = "设备不在线"
            status.end_time = datetime.datetime.now()
            print(f"❌ 设备 {ip} 不在线")
            return False
        
        print(f"✅ 设备 {ip} 在线")
        
        # 2. 建立SSH连接
        ssh_client, connect_message = self.ssh_connect(ip)
        if not ssh_client:
            status.ssh_connected = False
            status.error_message = connect_message
            status.end_time = datetime.datetime.now()
            print(f"❌ SSH连接失败: {connect_message}")
            return False
        
        status.ssh_connected = True
        print(f"✅ SSH连接成功")
        
        try:     
            # 检查文件是否已存在
            remote_file_path = "/etc/telegraf/telegraf.conf"
            # if self.check_remote_file_exists(ssh_client, remote_file_path):
                # print(f"✅ 设备 {ip} 已部署，无需操作")
                # status.execution_result = True
                # return True
            # 3. 拷贝文件
            copy_success, copy_message = self.copy_file(ssh_client, ip)
            status.file_copied = copy_success
            if not copy_success:
                status.error_message = copy_message
                status.end_time = datetime.datetime.now()
                print(f"❌ 文件拷贝失败: {copy_message}")
                return False
            
            print(f"✅ 文件拷贝成功")
            
            # 4. 执行命令
            command = f'sh /home/{self.username}/{self.script_name} {self.script_args}'
            execute_success, execute_message, output = self.execute_command(ssh_client, ip, command)
            status.script_executed = True
            status.execution_result = execute_success
            status.execution_output = output
            
            if not execute_success:
                status.error_message = execute_message
                status.end_time = datetime.datetime.now()
                print(f"❌ 命令执行失败: {execute_message}")
                if output:
                    print(f"   输出: {output}")
                return False
            
            print(f"✅ 命令执行成功")
            if output:
                print(f"   输出: {output}")
            
            status.end_time = datetime.datetime.now()
            print(f"🎉 设备 {ip} 部署完成")
            return True
            
        except Exception as e:
            error_msg = f"部署过程中发生异常: {str(e)}"
            status.error_message = error_msg
            status.end_time = datetime.datetime.now()
            print(f"❌ 部署到 {ip} 时发生错误: {error_msg}")
            return False
        finally:
            ssh_client.close()
           
    def get_wifi_ip_windows(self):
        """Windows系统获取WiFi IP"""
        try:
            result = subprocess.run(["ipconfig"], capture_output=True, text=True, encoding='gbk')
            lines = result.stdout.split('\n')
            
            in_wifi_section = False
            for line in lines:
                line_lower = line.lower()
                
                # 检测WiFi适配器部分
                if any(keyword in line_lower for keyword in ['wireless', 'wlan', 'wi-fi', '无线']):
                    in_wifi_section = True
                    continue
                
                if in_wifi_section:
                    # 查找IPv4地址
                    if 'ipv4' in line_lower or 'ip 地址' in line.lower():
                        parts = line.split(':')
                        if len(parts) > 1:
                            ip = parts[1].strip()
                            if ip and ip != '127.0.0.1' and not ip.startswith('169.254'):
                                return ip
                    
                    # 如果遇到新的适配器部分，退出WiFi部分
                    if '适配器' in line or 'adapter' in line_lower:
                        if not any(keyword in line_lower for keyword in ['wireless', 'wlan', 'wi-fi', '无线']):
                            in_wifi_section = False
            
            # 如果没找到，尝试备用方法
            print("未找到IP地址，默认返回3网段")
            return '192.168.3.9' # 默认返回3网段
            
        except Exception as e:
            print(f"Windows IP获取失败: {e}")
            return '192.168.3.9' # 默认返回3网段
            
    def scan_network(self):
        """扫描网络"""
        # 设置扫描的IP范围
        wifi_ip = self.get_wifi_ip_windows()
        segment = wifi_ip.rsplit('.', 1)[0]
        
        base_ip = f"{segment}."
        ip_list = [f"{base_ip}{i}" for i in range(2, 255)]
        
        print(f"开始扫描 {len(ip_list)} 个IP地址...")
        print("=" * 80)
        
        return ip_list
        
        # # 使用线程池并发扫描
        # with ThreadPoolExecutor(max_workers=30) as executor:
            # executor.map(self.check_ssh_connection, ip_list)
        
        # # 输出最终结果
        # self.print_results()
                
    def read_devices_from_csv(self, csv_file='device_info.csv'):
        """从CSV文件读取设备IP"""
        devices = []
        try:
            with open(csv_file, 'r', newline='', encoding='utf-8') as file:
                reader = csv.reader(file)
                header_skipped = False
                for row in reader:
                    if not row or not row[1].strip():
                        continue
                    
                    ip = row[1].strip()
                    
                    if not header_skipped and (ip.lower() == 'ip' or ip.lower() == 'ip地址'):
                        header_skipped = True
                        continue
                    
                    if self.is_valid_ip(ip):
                        devices.append(ip)
                    else:
                        print(f"⚠️  跳过无效的IP地址: {ip}")
                        
            return devices
        except FileNotFoundError:
            print(f"❌ 找不到文件 {csv_file}")
            print(f"   当前目录文件列表: {os.listdir('.')}")
            return []
        except Exception as e:
            print(f"❌ 读取CSV文件时发生错误: {str(e)}")
            return []
    
    def check_script_exists(self):
        """检查脚本文件是否存在"""
        if not os.path.exists(self.script_name):
            print(f"❌ 找不到脚本文件 {self.script_name}")
            print(f"   当前目录文件列表: {os.listdir('.')}")
            return False
        return True
    
    def print_status_table(self):
        """打印设备状态表格"""
        table_data = []
        
        for ip, status in self.device_statuses.items():
            # 在线状态
            online_status = "✅ 在线" if status.online else "❌ 离线"
            
            # SSH连接状态
            ssh_status = "✅ 成功" if status.ssh_connected else "❌ 失败"
            if status.ssh_connected is None:
                ssh_status = "⏳ 未尝试"
            
            # 文件拷贝状态
            copy_status = "✅ 成功" if status.file_copied else "❌ 失败"
            if status.file_copied is None:
                copy_status = "⏳ 未尝试"
            
            # 脚本执行状态
            execute_status = "✅ 成功" if status.script_executed else "❌ 失败"
            if status.script_executed is None:
                execute_status = "⏳ 未尝试"
            
            # 执行结果
            result_status = "✅ 成功" if status.execution_result else "❌ 失败"
            if status.execution_result is None:
                result_status = "⏳ 未执行"
            
            # 执行时间
            if status.start_time and status.end_time:
                duration = (status.end_time - status.start_time).total_seconds()
                time_str = f"{duration:.1f}s"
            else:
                time_str = "N/A"
            
            table_data.append([
                ip,
                online_status,
                ssh_status,
                copy_status,
                execute_status,
                result_status,
                status.error_message or "无",
                time_str
            ])
        
        headers = [
            "IP地址", 
            "在线状态", 
            "SSH连接", 
            "文件拷贝", 
            "脚本执行", 
            "执行结果", 
            "错误信息", 
            "耗时"
        ]
        
        print("\n" + "="*120)
        print("📊 设备部署状态详情")
        print("="*120)
        print(tabulate(table_data, headers=headers, tablefmt="grid", stralign="left"))
    
    def print_summary(self):
        """打印部署总结"""
        total_devices = len(self.device_statuses)
        successful = sum(1 for status in self.device_statuses.values() 
                        if status.execution_result is True)
        failed = total_devices - successful
        
        online_devices = sum(1 for status in self.device_statuses.values() 
                           if status.online is True)
        ssh_success = sum(1 for status in self.device_statuses.values() 
                         if status.ssh_connected is True)
        copy_success = sum(1 for status in self.device_statuses.values() 
                          if status.file_copied is True)
        
        success_rate = (successful / total_devices * 100) if total_devices > 0 else 0
        online_rate = (online_devices / total_devices * 100) if total_devices > 0 else 0
        
        print("\n" + "="*60)
        print("📊 部署统计总结")
        print("="*60)
        print(f"总设备数: {total_devices}")
        print(f"在线设备: {online_devices} ({online_rate:.1f}%)")
        print(f"SSH连接成功: {ssh_success}")
        print(f"文件拷贝成功: {copy_success}")
        print(f"成功部署: {successful} ({success_rate:.1f}%)")
        print(f"部署失败: {failed}")
        
        # 显示失败设备详情
        failed_devices = [ip for ip, status in self.device_statuses.items() 
                         if status.execution_result is not True]
        if failed_devices:
            print(f"\n❌ 失败设备: {', '.join(failed_devices)}")
    
    def save_detailed_report(self):
        """保存详细部署报告"""
        timestamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
        report_filename = f"deployment_detailed_report_{timestamp}.txt"
        
        with open(report_filename, 'w', encoding='utf-8') as f:
            f.write("详细设备部署报告\n")
            f.write("=" * 80 + "\n")
            f.write(f"部署时间: {datetime.datetime.now()}\n")
            f.write(f"脚本文件: {self.script_name}\n")
            f.write(f"脚本参数: {self.script_args}\n")
            f.write(f"SSH用户: {self.username}\n\n")
            
            for ip, status in self.device_statuses.items():
                f.write(f"设备: {ip}\n")
                f.write(f"在线状态: {'在线' if status.online else '离线'}\n")
                f.write(f"SSH连接: {'成功' if status.ssh_connected else '失败'}\n")
                f.write(f"文件拷贝: {'成功' if status.file_copied else '失败'}\n")
                f.write(f"脚本执行: {'执行' if status.script_executed else '未执行'}\n")
                f.write(f"执行结果: {'成功' if status.execution_result else '失败'}\n")
                f.write(f"错误信息: {status.error_message or '无'}\n")
                
                if status.start_time and status.end_time:
                    duration = (status.end_time - status.start_time).total_seconds()
                    f.write(f"执行耗时: {duration:.1f}秒\n")
                
                if status.execution_output:
                    f.write(f"执行输出:\n{status.execution_output}\n")
                
                f.write("-" * 40 + "\n")
        
        print(f"📋 详细报告已保存到: {report_filename}")
        return report_filename

def parse_arguments():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(description='批量部署设备脚本')
    parser.add_argument('--username', '-u', default='linaro', help='SSH用户名 (默认: linaro)')
    parser.add_argument('--password', '-p', default='ZXcm_1@2#3', help='SSH密码 (默认: password)')
    parser.add_argument('--script-args', '-a', help='传递给脚本的参数 (默认: reboot)')
    parser.add_argument('--script-name', '-s',  default='setupTelegraf.sh', help='要部署的脚本文件名 (必须指定)')
    parser.add_argument('--csv-file', '-c', default='sn_info.csv', help='设备列表CSV文件 (默认: devices3.csv)')
    parser.add_argument('--threads', '-t', type=int, default=5, help='并发线程数 (默认: 5)')
    parser.add_argument('--timeout', '-to', type=int, default=15, help='SSH连接超时时间(秒) (默认: 15)')
    
    return parser.parse_args()

def main():
    # 安装tabulate库检查
    try:
        import tabulate
    except ImportError:
        print("❌ 需要安装tabulate库，请运行: pip install tabulate")
        sys.exit(1)
    
    # 解析命令行参数
    args = parse_arguments()
    
    # 创建部署器实例
    deployer = DeviceDeployer(
        username=args.username,
        password=args.password,
        script_args=args.script_args,
        script_name=args.script_name
    )
    
    # 检查脚本文件是否存在
    # if not deployer.check_script_exists():
        # sys.exit(1)
        
    # 扫描设备并保存设备列表
    scan_devices()
    
    # 读取设备列表
    devices = deployer.read_devices_from_csv(args.csv_file)
    # devices = deployer.scan_network()
    if not devices:
        print("❌ 没有找到可用的设备IP")
        sys.exit(1)
    
    print(f"📋 部署配置:")
    print(f"  脚本文件: {deployer.script_name}")
    print(f"  脚本参数: {deployer.script_args}")
    print(f"  SSH用户: {deployer.username}")
    print(f"  设备文件: {args.csv_file}")
    print(f"  并发线程: {min(args.threads, len(devices))}")
    print(f"  超时时间: {args.timeout}秒")
    print(f"  开始遍历 {len(devices)} 个ip")
    print("开始批量部署...\n")
    
    # 设置最大线程数
    max_workers = min(args.threads, len(devices))
    
    # 使用线程池进行批量部署
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        future_to_ip = {executor.submit(deployer.deploy_to_device, ip): ip for ip in devices}
        
        for future in future_to_ip:
            ip = future_to_ip[future]
            try:
                future.result()
            except Exception as e:
                print(f"❌ 处理设备 {ip} 时发生未预期异常: {str(e)}")
    
    # 输出详细状态表格
    deployer.print_status_table()
    
    # 输出总结
    deployer.print_summary()
    
    # 保存详细报告
    deployer.save_detailed_report()
    
    # 根据部署结果返回退出码
    failed_count = sum(1 for status in deployer.device_statuses.values() 
                      if status.execution_result is not True)
    
    if failed_count > 0:
        print(f"\n⚠️  有 {failed_count} 个设备部署失败，请检查详细报告进行后续处理。")
        sys.exit(1)
    else:
        print("\n🎉 所有设备部署成功！")
        sys.exit(0)

if __name__ == "__main__":
    main()