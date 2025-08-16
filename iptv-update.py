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
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from socketserver import ThreadingMixIn

# 全局事件用于手动触发更新
manual_update_event = threading.Event()

# 配置日志记录
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s',
    handlers=[
        logging.StreamHandler()
    ]
)

# 默认配置（如果配置文件缺失）
DEFAULT_CONFIG = {
    'target_url': "http://117.72.68.25:9230/latest.txt",
    'update_interval': 5,  # 更新间隔（分钟）
    'max_keep_files': 30,  # 保留的最新文件数量
    'http_port': 8000,  # HTTP服务器端口
    'output_dir': "m3u_files",  # 文件输出目录
    'current_m3u': "current.m3u",  # 当前使用的M3U文件名
    'auto_update': True,  # 是否启用自动更新（新增）
    'enable_http_server': True,  # 是否启用HTTP服务器（新增）
    'log_level': "INFO"  # 日志级别（新增）
}


# 加载配置
def load_config():
    try:
        if os.path.exists('config.json'):
            with open('config.json', 'r') as f:
                config = json.load(f)
                # 合并默认配置和用户配置
                logging.info(f"加载配置文件成功")
                return {**DEFAULT_CONFIG, **config}
        logging.info(f"未找到配置文件，使用默认配置")
        return DEFAULT_CONFIG
    except Exception as e:
        logging.error(f"加载配置文件失败，使用默认配置: {e}")
        return DEFAULT_CONFIG


CONFIG = load_config()

# 应用日志级别
log_level = getattr(logging, CONFIG['log_level'].upper(), logging.INFO)
logging.getLogger().setLevel(log_level)


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """支持多线程的HTTP服务器"""
    pass


class CustomHTTPRequestHandler(SimpleHTTPRequestHandler):
    """自定义HTTP请求处理程序，添加API端点"""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=os.path.abspath(CONFIG['output_dir']), **kwargs)

    def do_GET(self):
        # 手动更新端点
        if self.path == "/update":
            self.send_response(200)
            self.send_header("Content-type", "application/json")
            self.end_headers()
            response = {"status": "success", "message": "Manual update triggered"}
            self.wfile.write(json.dumps(response).encode('utf-8'))
            logging.info("收到HTTP手动更新请求")
            manual_update_event.set()
        # 状态端点
        elif self.path == "/status":
            self.send_response(200)
            self.send_header("Content-type", "application/json")
            self.end_headers()
            status = {
                "status": "running",
                "last_update": last_update_time.isoformat() if last_update_time else None,
                "auto_update": CONFIG['auto_update'],
                "update_interval": CONFIG['update_interval'],
                "files_available": len(get_available_files())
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

    def log_message(self, format, *args):
        """禁用默认控制台日志"""
        pass


def get_available_files():
    """获取可用文件列表"""
    try:
        files = []
        for f in os.listdir(CONFIG['output_dir']):
            if f.endswith('.m3u'):
                file_path = os.path.join(CONFIG['output_dir'], f)
                if os.path.isfile(file_path):
                    files.append({
                        "name": f,
                        "size": os.path.getsize(file_path),
                        "modified": os.path.getmtime(file_path)
                    })
        # 按修改时间排序（最新的在前）
        files.sort(key=lambda x: x['modified'], reverse=True)
        return files
    except Exception:
        return []


def start_http_server(port, directory):
    """启动HTTP文件服务器"""
    # 确保输出目录存在
    os.makedirs(directory, exist_ok=True)

    server_address = ('', port)
    httpd = ThreadedHTTPServer(server_address, CustomHTTPRequestHandler)
    logging.info(f"HTTP服务器启动，访问地址: http://{get_local_ip()}:{port}")
    logging.info(f"  手动更新: http://{get_local_ip()}:{port}/update")
    logging.info(f"  状态检查: http://{get_local_ip()}:{port}/status")
    logging.info(f"  当前配置: http://{get_local_ip()}:{port}/config")
    httpd.serve_forever()


def get_local_ip():
    """获取本机局域网IP"""
    import socket
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"
    finally:
        s.close()


def download_content(url):
    """下载URL内容并返回解码后的文本"""
    try:
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36"
        }
        response = requests.get(url, headers=headers, timeout=15)
        response.raise_for_status()

        # 使用chardet检测编码
        encoding = chardet.detect(response.content)['encoding']

        # 常见中文编码回退
        encodings_to_try = [encoding] if encoding else []
        encodings_to_try += ['gbk', 'gb18030', 'utf-8', 'big5', 'latin1']

        for enc in encodings_to_try:
            try:
                return response.content.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue

        # 最终尝试使用replace错误处理
        return response.content.decode('utf-8', errors='replace')
    except Exception as e:
        logging.error(f"下载/解码失败: {e}\n{traceback.format_exc()}")
        return None


def save_as_m3u(content, filename):
    """将内容保存为M3U文件"""
    try:
        # 确保输出目录存在
        os.makedirs(CONFIG['output_dir'], exist_ok=True)

        # 完整文件路径
        filepath = os.path.join(CONFIG['output_dir'], filename)

        # 保存历史文件
        with open(filepath, 'w', encoding='utf-8') as f:
            f.write(content)

        # 更新当前M3U文件
        current_path = os.path.join(CONFIG['output_dir'], CONFIG['current_m3u'])
        with open(current_path, 'w', encoding='utf-8') as f:
            f.write(content)

        return True
    except Exception as e:
        logging.error(f"保存M3U文件失败: {e}\n{traceback.format_exc()}")
        return False


def cleanup_old_files():
    """清理旧的历史文件"""
    try:
        # 获取所有历史文件
        files = []
        for f in os.listdir(CONFIG['output_dir']):
            full_path = os.path.join(CONFIG['output_dir'], f)
            if (f.startswith('latest_') and
                    f.endswith('.m3u') and
                    os.path.isfile(full_path)):
                files.append((full_path, os.path.getmtime(full_path)))

        # 按修改时间排序（旧文件在前）
        files.sort(key=lambda x: x[1])

        # 删除超出保留数量的旧文件
        if len(files) > CONFIG['max_keep_files']:
            for i in range(len(files) - CONFIG['max_keep_files']):
                os.remove(files[i][0])
                logging.info(f"已删除旧文件: {os.path.basename(files[i][0])}")
        return True
    except Exception as e:
        logging.error(f"清理旧文件失败: {e}")
        return False


# 全局变量记录最后更新时间
last_update_time = None


def perform_update():
    """执行更新操作"""
    global last_update_time

    # 生成带时间戳的文件名
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    filename = f"latest_{timestamp}.m3u"

    # 下载并保存内容
    content = download_content(CONFIG['target_url'])
    if content:
        if save_as_m3u(content, filename):
            last_update_time = datetime.now()
            logging.info(f"M3U文件已保存: {filename}")

            # 清理旧文件
            cleanup_old_files()
            return True
    return False


def update_content():
    """定期更新内容，支持手动触发"""
    logging.info("M3U更新服务启动")
    logging.info(f"自动更新: {'启用' if CONFIG['auto_update'] else '禁用'}")

    # 初始更新
    if CONFIG['auto_update']:
        perform_update()

    while True:
        try:
            # 检查手动更新触发
            if manual_update_event.is_set():
                manual_update_event.clear()
                logging.info("执行手动更新...")
                perform_update()

            if CONFIG['auto_update']:
                # 等待下次自动更新
                sleep_minutes = CONFIG['update_interval']
                logging.info(f"下次自动更新在 {sleep_minutes} 分钟后...")

                # 将等待时间分成小段，以便响应手动更新
                sleep_seconds = sleep_minutes * 60
                while sleep_seconds > 0:
                    # 每10秒检查一次手动更新事件
                    chunk = min(10, sleep_seconds)
                    time.sleep(chunk)
                    sleep_seconds -= chunk

                    if manual_update_event.is_set():
                        manual_update_event.clear()
                        logging.info("执行手动更新...")
                        perform_update()
                        # 重置自动更新计时器
                        break

                # 如果没有被打断，则执行自动更新
                if sleep_seconds <= 0:
                    logging.info("执行自动更新...")
                    perform_update()
            else:
                # 自动更新禁用时，等待手动触发
                logging.info("自动更新已禁用，等待手动触发...")
                manual_update_event.wait()
                manual_update_event.clear()
                logging.info("执行手动更新...")
                perform_update()

        except KeyboardInterrupt:
            logging.info("用户中断，服务停止")
            break
        except Exception as e:
            logging.error(f"更新过程中出错: {e}\n{traceback.format_exc()}")
            time.sleep(60)


if __name__ == "__main__":
    # 确保输出目录存在
    os.makedirs(CONFIG['output_dir'], exist_ok=True)

    # 创建初始空文件
    init_file = os.path.join(CONFIG['output_dir'], CONFIG['current_m3u'])
    if not os.path.exists(init_file):
        with open(init_file, 'w') as f:
            f.write("# 等待第一次更新...")

    # 启动HTTP服务器线程（如果启用）
    if CONFIG['enable_http_server']:
        http_thread = threading.Thread(
            target=start_http_server,
            args=(CONFIG['http_port'], CONFIG['output_dir']),
            daemon=True
        )
        http_thread.start()
        logging.info(f"HTTP服务器已启用，端口: {CONFIG['http_port']}")
    else:
        logging.info("HTTP服务器已禁用")

    # 在主线程中运行更新服务
    try:
        update_content()
    except Exception as e:
        logging.error(f"服务启动失败: {e}\n{traceback.format_exc()}")
    finally:
        logging.info("服务已停止")
