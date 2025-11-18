#!/bin/sh
# 安装telegraf
wget -q https://repos.influxdata.com/influxdata-archive_compat.key 
echo '393e8779c89ac8d958f81f942f9ad7fb82a25e133faddaf92e15b16e6ac9ce4c influxdata-archive_compat.key' | sha256sum -c && cat influxdata-archive_compat.key | gpg --dearmor | sudo tee /etc/apt/trusted.gpg.d/influxdata-archive_compat.gpg > /dev/null 
echo 'deb [signed-by=/etc/apt/trusted.gpg.d/influxdata-archive_compat.gpg] https://repos.influxdata.com/debian stable main' | sudo tee /etc/apt/sources.list.d/influxdata.list
sudo apt update && sudo apt install telegraf -y # 安装1.36.1

# 复制telegraf配置文件
sudo tee /etc/telegraf/telegraf.conf << EOF
[global_tags]
  # 可以添加全局标签，将附加到所有指标
  # dc = "us-east-1" # will tag all metrics with dc=us-east-1
  # rack = "1a"
  ## Environment variables can be used as tags, and throughout the config file
  user = "$USER"

[agent]
  interval = "10s"
  round_interval = true
  metric_batch_size = 1000
  metric_buffer_limit = 10000
  collection_jitter = "0s"
  flush_interval = "10s"
  flush_jitter = "0s"
  precision = ""
  hostname = "ZXT-300291"
  omit_hostname = false

# 输入插件 - 收集系统和Docker容器指标
[[inputs.cpu]]
  percpu = true
  totalcpu = true
  collect_cpu_time = false
  report_active = false

[[inputs.disk]]

[[inputs.diskio]]

[[inputs.kernel]]

  
[[inputs.mem]]

[[inputs.net]]

[[inputs.nstat]]

[[inputs.interrupts]]

[[inputs.processes]]

[[inputs.swap]]

[[inputs.system]]

[[inputs.linux_sysctl_fs]]


# 输出到中央服务器
[[outputs.influxdb]]
  urls = ["http://47.93.189.104:808"]  # 替换为实际IP
  database = "telegraf"
  username = "telegraf"
  password = "TelegrafPass123"
  timeout = "5s"
  skip_database_creation = true  # 假设数据库已存在


EOF


# 获取设备id
# 尝试从设备树获取序列号
if [ -f /proc/device-tree/serial-number ]; then
    # ID=$(sudo cat /proc/device-tree/serial-number)
    ID=$(sudo deviceinfo get 1)
    # 使用 awk 获取最后6个字符（兼容POSIX）
    # ID=$(echo "$SERIAL" | awk '{print substr($0, length($0)-5, 6)}')
else
    # 使用MAC地址作为后备方案
    if [ -f /sys/class/net/eth0/address ]; then
        MAC=$(cat /sys/class/net/eth0/address | tr -d ':' | tr -d '\n')
        ID=$(echo "$MAC" | awk '{print substr($0, length($0)-5, 6)}')
    else
        # 最终使用随机ID（使用系统内置命令）
        if command -v md5sum >/dev/null 2>&1; then
            ID=$(date +%s%N | md5sum | cut -c 1-6)
        else
            # 如果没有md5sum，使用其他方法生成随机ID
            ID=$(date +%s | awk '{print substr($0, length($0)-5, 6)}')
        fi
    fi
fi

echo "${ID}" | sudo tee /etc/telegraf/device_id

# 使用sed替换hostname配置
sudo sed -i "s/^  hostname = .*/  hostname = \"$ID\"/" /etc/telegraf/telegraf.conf

sudo systemctl enable telegraf
sudo systemctl restart telegraf