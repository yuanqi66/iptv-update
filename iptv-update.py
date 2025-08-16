# -*- coding: utf-8 -*-
"""
@time:      2025/8/2 20:43
@File:      iptv-update.py
@email:     1252429141@qq.com
@Author:    袁琪
"""

import requests
import time
import os
import threading
import logging
import traceback
import json
import chardet
import socket
import sys
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn
from logging.handlers import RotatingFileHandler
import subprocess

# 全局事件用于手动触发更新
manual_update_event = threading.Event()


# 配置日志记录
def setup_logging():
    """配置日志系统，使用UTF-8编码并实时刷新"""
    logger = logging.getLogger()
    logger.setLevel(logging.INFO)

    # 创建日志目录
    log_dir = "logs"
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, "iptv-updater.log")

    # 控制台日志处理器
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

    # 自定义处理器类实现实时刷新
    class FlushingRotatingFileHandler(RotatingFileHandler):
        def emit(self, record):
            super().emit(record)
            self.flush()  # 确保每次写入后立即刷新

    # 使用支持实时刷新的轮转处理器
    rotating_handler = FlushingRotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,  # 10MB
        backupCount=5,
        encoding='utf-8',
        delay=False  # 立即打开文件
    )
    rotating_handler.setFormatter(logging.Formatter('%(asctime)s - %(levelname)s - %(message)s'))

    logger.addHandler(console_handler)
    logger.addHandler(rotating_handler)

    return logger


# 初始化日志
logger = setup_logging()

# 默认配置（如果配置文件缺失）
DEFAULT_CONFIG = {
    'target_url': "http://117.72.68.25:9230/latest.txt",
    'update_interval': 5,  # 更新间隔（分钟）
    'max_keep_files': 30,  # 保留的最新文件数量
    'http_port': 8000,  # HTTP服务器端口（容器内端口）
    'external_port': 8000,  # 宿主机映射端口
    'output_dir': "m3u_files",  # 文件输出目录
    'current_m3u': "current.m3u",  # 当前使用的M3U文件名
    'auto_update': True,  # 是否启用自动更新
    'enable_http_server': True,  # 是否启用HTTP服务器
    'log_level': "INFO",  # 日志级别
    'timeout': 15,  # 请求超时时间（秒）
    'log_dir': "logs",  # 日志目录
    'log_file': "iptv-updater.log",  # 日志文件名
    'host_ip': "localhost"  # 宿主机IP
}


# 检测是否在容器中运行
def is_running_in_container():
    """检测是否在Docker容器中运行"""
    try:
        # 方法1: 检查 /.dockerenv 文件是否存在
        if os.path.exists('/.dockerenv'):
            return True

        # 方法2: 检查 cgroup 信息
        if os.path.exists('/proc/self/cgroup'):
            with open('/proc/self/cgroup', 'r') as f:
                cgroup_content = f.read()
                if 'docker' in cgroup_content or 'kubepods' in cgroup_content:
                    return True

        # 方法3: 检查主机名
        hostname = socket.gethostname()
        if hostname.endswith('docker') or hostname.endswith('container'):
            return True

    except Exception:
        pass

    return False


# 获取本机所有可用IP地址
def get_local_ips():
    """获取本机所有网络接口的IP地址"""
    ips = []
    try:
        # 获取主机名
        host_name = socket.gethostname()

        # 获取所有IP地址
        ip_list = socket.getaddrinfo(host_name, None)

        for ip in ip_list:
            ip_addr = ip[4][0]
            # 过滤掉IPv6和回环地址
            if ':' not in ip_addr and not ip_addr.startswith('127.'):
                ips.append(ip_addr)

        # 如果没有找到有效IP，尝试获取默认IP
        if not ips:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                # 连接到公共DNS服务器
                s.connect(("8.8.8.8", 80))
                ips.append(s.getsockname()[0])
            except Exception:
                ips.append("127.0.0.1")
            finally:
                s.close()

    except Exception as e:
        logger.warning(f"获取本地IP失败: {str(e)}")
        ips.append("127.0.0.1")

    return ips


# 加载配置
def load_config():
    """加载配置文件，支持环境变量覆盖"""
    try:
        config = DEFAULT_CONFIG.copy()

        # 1. 尝试从配置文件加载
        if os.path.exists('config.json'):
            with open('config.json', 'r') as f:
                file_config = json.load(f)
                config.update(file_config)
                logger.info("从配置文件加载配置成功")

        # 2. 尝试从环境变量加载
        for key in config:
            env_key = f"IPTV_{key.upper()}"
            if env_key in os.environ:
                value = os.environ[env_key]

                # 尝试转换为正确的类型
                if key in ['update_interval', 'max_keep_files', 'http_port', 'external_port', 'timeout']:
                    try:
                        value = int(value)
                    except ValueError:
                        logger.warning(f"环境变量 {env_key} 的值 {value} 无法转换为整数，使用默认值")
                        continue
                elif key in ['auto_update', 'enable_http_server']:
                    value = value.lower() in ['true', '1', 'yes']

                config[key] = value
                logger.info(f"从环境变量覆盖配置: {key}={value}")

        # 3. 自动检测宿主机IP（如果未指定）
        if config['host_ip'] == "localhost":
            # 获取所有本地IP
            local_ips = get_local_ips()

            # 优先选择192.168.x.x或10.x.x.x等常见局域网IP
            preferred_ip = None
            for ip in local_ips:
                if ip.startswith('192.168.') or ip.startswith('10.'):
                    preferred_ip = ip
                    break

            # 如果没有找到首选IP，选择第一个非127.0.0.1的IP
            if not preferred_ip and local_ips:
                for ip in local_ips:
                    if ip != "127.0.0.1":
                        preferred_ip = ip
                        break

            # 如果找到有效IP，使用它
            if preferred_ip:
                config['host_ip'] = preferred_ip
                logger.info(f"自动检测到本地IP: {preferred_ip}")
            else:
                config['host_ip'] = "127.0.0.1"
                logger.info("使用默认IP: 127.0.0.1")

        # 应用日志级别
        log_level = getattr(logging, config['log_level'].upper(), logging.INFO)
        logger.setLevel(log_level)

        return config
    except Exception as e:
        logger.error(f"加载配置失败，使用默认配置: {str(e)}")
        logger.debug(traceback.format_exc())
        return DEFAULT_CONFIG


CONFIG = load_config()


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """支持多线程的HTTP服务器"""
    pass


class CustomHTTPRequestHandler(SimpleHTTPRequestHandler):
    """自定义HTTP请求处理程序，添加API端点"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=os.path.abspath(CONFIG['output_dir']), **kwargs)

    def do_GET(self):
        """处理GET请求"""
        try:
            # 手动更新端点
            if self.path == "/update":
                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                response = {"status": "success", "message": "Manual update triggered"}
                self.wfile.write(json.dumps(response).encode('utf-8'))
                logger.info("收到HTTP手动更新请求")
                manual_update_event.set()

            # 状态端点
            elif self.path == "/status":
                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                status = {
                    "status": "running",
                    "auto_update": CONFIG['auto_update'],
                    "update_interval": CONFIG['update_interval'],
                    "files_available": len(get_available_files()),
                    "host_ip": CONFIG['host_ip'],
                    "http_port": CONFIG['http_port'],
                    "external_port": CONFIG['external_port'],
                    "is_container": is_running_in_container()
                }
                self.wfile.write(json.dumps(status).encode('utf-8'))

            # 配置端点
            elif self.path == "/config":
                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                # 返回配置但不包含敏感信息
                safe_config = {k: v for k, v in CONFIG.items() if k != "target_url"}
                self.wfile.write(json.dumps(safe_config).encode('utf-8'))

            # 文件列表端点
            elif self.path == "/files":
                self.send_response(200)
                self.send_header("Content-type", "application/json")
                self.end_headers()
                files = get_available_files()
                self.wfile.write(json.dumps({"files": files}).encode('utf-8'))

            # 默认文件服务
            else:
                super().do_GET()

        except Exception as e:
            logger.error(f"处理请求 {self.path} 时出错: {str(e)}")
            self.send_error(500, f"Internal Server Error: {str(e)}")

    def log_message(self, format, *args):
        """禁用默认控制台日志"""
        pass


def get_available_files():
    """获取可用文件列表"""
    try:
        files = []
        output_dir = CONFIG['output_dir']

        if not os.path.exists(output_dir):
            return []

        for f in os.listdir(output_dir):
            file_path = os.path.join(output_dir, f)
            if os.path.isfile(file_path) and f.endswith('.m3u'):
                files.append({
                    "name": f,
                    "size": os.path.getsize(file_path),
                    "modified": os.path.getmtime(file_path)
                })

        # 按修改时间排序（最新的在前）
        files.sort(key=lambda x: x['modified'], reverse=True)
        return files
    except Exception as e:
        logger.error(f"获取文件列表失败: {str(e)}")
        return []


def start_http_server(port, directory):
    """启动HTTP文件服务器"""
    try:
        # 确保输出目录存在
        os.makedirs(directory, exist_ok=True)

        server_address = ('', port)
        httpd = ThreadedHTTPServer(server_address, CustomHTTPRequestHandler)

        # 使用本地IP和端口
        host_ip = CONFIG['host_ip']
        http_port = CONFIG['http_port']
        external_port = CONFIG['external_port']

        # 检测是否在容器中运行
        in_container = is_running_in_container()

        if in_container:
            # 容器环境
            logger.info(f"容器内部服务地址: http://0.0.0.0:{http_port}")
            logger.info(f"外部访问地址: http://{host_ip}:{external_port}")
            logger.info(f"  手动更新: http://{host_ip}:{external_port}/update")
            logger.info(f"  状态检查: http://{host_ip}:{external_port}/status")
            logger.info(f"  当前配置: http://{host_ip}:{external_port}/config")
        else:
            # 本地环境
            logger.info(f"服务启动地址: http://{host_ip}:{http_port}")
            logger.info(f"  手动更新: http://{host_ip}:{http_port}/update")
            logger.info(f"  状态检查: http://{host_ip}:{http_port}/status")
            logger.info(f"  当前配置: http://{host_ip}:{http_port}/config")

        httpd.serve_forever()
    except Exception as e:
        logger.error(f"启动HTTP服务器失败: {str(e)}")
        logger.debug(traceback.format_exc())


def download_content(url):
    """下载URL内容并返回解码后的文本"""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        }
        response = requests.get(url, headers=headers, timeout=CONFIG['timeout'])
        response.raise_for_status()

        # 使用chardet检测编码
        detected = chardet.detect(response.content)
        encoding = detected['encoding'] or 'utf-8'
        confidence = detected['confidence'] or 0

        # 常见中文编码回退
        encodings_to_try = [encoding] if confidence > 0.7 else []
        encodings_to_try += ['utf-8', 'gbk', 'gb18030', 'big5', 'latin1']

        for enc in encodings_to_try:
            try:
                return response.content.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue

        # 最终尝试使用replace错误处理
        return response.content.decode('utf-8', errors='replace')
    except Exception as e:
        logger.error(f"下载/解码失败: {str(e)}")
        logger.debug(f"URL: {url}")
        logger.debug(traceback.format_exc())
        return None


def save_as_m3u(content, filename):
    """将内容保存为M3U文件"""
    try:
        output_dir = CONFIG['output_dir']

        # 确保输出目录存在
        os.makedirs(output_dir, exist_ok=True)

        # 保存历史文件
        filepath = os.path.join(output_dir, filename)
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)

        # 更新当前M3U文件
        current_path = os.path.join(output_dir, CONFIG['current_m3u'])
        with open(current_path, 'w', encoding='utf-8') as f:
            f.write(content)

        return True
    except Exception as e:
        logger.error(f"保存M3U文件失败: {str(e)}")
        logger.debug(traceback.format_exc())
        return False


def cleanup_old_files():
    """清理旧的历史文件"""
    try:
        output_dir = CONFIG['output_dir']
        max_keep = CONFIG['max_keep_files']

        if not os.path.exists(output_dir):
            return True

        # 获取所有历史文件
        files = []
        for f in os.listdir(output_dir):
            if f.startswith('latest_') and f.endswith('.m3u'):
                full_path = os.path.join(output_dir, f)
                if os.path.isfile(full_path):
                    files.append((full_path, os.path.getmtime(full_path)))

        # 按修改时间排序（旧文件在前）
        files.sort(key=lambda x: x[1])

        # 删除超出保留数量的旧文件
        if len(files) > max_keep:
            for i in range(len(files) - max_keep):
                file_path = files[i][0]
                os.remove(file_path)
                logger.info(f"已删除旧文件: {os.path.basename(file_path)}")

        return True
    except Exception as e:
        logger.error(f"清理旧文件失败: {str(e)}")
        logger.debug(traceback.format_exc())
        return False


def perform_update():
    """执行更新操作"""
    try:
        # 生成带时间戳的文件名
        timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        filename = f"latest_{timestamp}.m3u"

        # 下载并保存内容
        content = download_content(CONFIG['target_url'])
        if not content:
            logger.error("下载内容为空，跳过保存")
            return False

        if not save_as_m3u(content, filename):
            logger.error("保存文件失败")
            return False

        logger.info(f"M3U文件已保存: {filename}")

        # 清理旧文件
        cleanup_old_files()
        return True

    except Exception as e:
        logger.error(f"执行更新失败: {str(e)}")
        logger.debug(traceback.format_exc())
        return False


def update_content():
    """定期更新内容，支持手动触发"""
    logger.info("=" * 50)
    logger.info("M3U更新服务启动")
    logger.info(f"自动更新: {'启用' if CONFIG['auto_update'] else '禁用'}")
    logger.info(f"更新间隔: {CONFIG['update_interval']} 分钟")
    logger.info(f"目标URL: {CONFIG['target_url']}")
    logger.info(f"输出目录: {CONFIG['output_dir']}")
    logger.info(f"本地IP: {CONFIG['host_ip']}")
    logger.info(f"HTTP端口: {CONFIG['http_port']}")
    logger.info(f"日志文件: {os.path.join(CONFIG['log_dir'], CONFIG['log_file'])}")
    logger.info(f"运行环境: {'容器' if is_running_in_container() else '本地'}")
    logger.info("=" * 50)

    # 确保输出目录存在
    os.makedirs(CONFIG['output_dir'], exist_ok=True)

    # 创建初始空文件
    init_file = os.path.join(CONFIG['output_dir'], CONFIG['current_m3u'])
    if not os.path.exists(init_file):
        with open(init_file, 'w') as f:
            f.write("# 等待第一次更新...")
        logger.info("创建初始文件")

    # 启动HTTP服务器线程（如果启用）
    if CONFIG['enable_http_server']:
        http_thread = threading.Thread(
            target=start_http_server,
            args=(CONFIG['http_port'], CONFIG['output_dir']),
            daemon=True
        )
        http_thread.start()

        in_container = is_running_in_container()
        if in_container:
            logger.info(f"HTTP服务器已启用，容器内端口: {CONFIG['http_port']}")
            logger.info(f"外部访问地址: http://{CONFIG['host_ip']}:{CONFIG['external_port']}")
        else:
            logger.info(f"HTTP服务器已启用: http://{CONFIG['host_ip']}:{CONFIG['http_port']}")
    else:
        logger.info("HTTP服务器已禁用")

    # 初始更新
    if CONFIG['auto_update']:
        logger.info("执行初始更新...")
        perform_update()

    # 主循环
    while True:
        try:
            # 检查手动更新触发
            if manual_update_event.is_set():
                manual_update_event.clear()
                logger.info("执行手动更新...")
                perform_update()

            if CONFIG['auto_update']:
                # 等待下次自动更新
                sleep_minutes = CONFIG['update_interval']
                logger.info(f"下次自动更新在 {sleep_minutes} 分钟后...")

                # 将等待时间分成小段，以便响应手动更新
                sleep_seconds = sleep_minutes * 60
                interval = 10  # 检查间隔（秒）

                while sleep_seconds > 0:
                    # 等待一小段时间或直到事件被设置
                    wait_time = min(interval, sleep_seconds)
                    manual_update_event.wait(wait_time)

                    if manual_update_event.is_set():
                        manual_update_event.clear()
                        logger.info("执行手动更新...")
                        perform_update()
                        # 重置自动更新计时器
                        break

                    sleep_seconds -= wait_time

                # 如果没有被打断，则执行自动更新
                if sleep_seconds <= 0:
                    logger.info("执行自动更新...")
                    perform_update()
            else:
                # 自动更新禁用时，等待手动触发
                logger.info("自动更新已禁用，等待手动触发...")
                manual_update_event.wait()
                manual_update_event.clear()
                logger.info("执行手动更新...")
                perform_update()

        except KeyboardInterrupt:
            logger.info("用户中断，服务停止")
            break
        except Exception as e:
            logger.error(f"更新过程中出错: {str(e)}")
            logger.debug(traceback.format_exc())
            time.sleep(60)


if __name__ == "__main__":
    try:
        update_content()
    except Exception as e:
        logger.critical(f"服务启动失败: {str(e)}")
        logger.debug(traceback.format_exc())
    finally:
        logger.info("服务已停止")