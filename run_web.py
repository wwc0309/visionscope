"""启动本地文档问答网页与API；依赖、模型和前端构建需提前准备。"""

import argparse
import logging
import os
from pathlib import Path
import sys

# 默认只监听本机；公网访问、TLS与反向代理另行配置。
HOST = '127.0.0.1'
PORT = 8000


def main() -> int:
    """检查显式运行配置，启动一个服务进程；不安装、下载或训练。"""
    parser = argparse.ArgumentParser(description='运行VisionScope本地网页与API')
    parser.add_argument('--check', action='store_true', help='只检查启动配置，不装配模型或启动服务')
    arguments = parser.parse_args()
    root = Path(__file__).resolve().parent
    if not (root / 'frontend/dist/index.html').is_file():
        print('未找到网页构建。请在frontend目录先执行npm ci和npm run build。')
        return 2
    if len(os.environ.get('VISION_API_TOKEN', '')) < 24:
        print('请在运行环境设置VISION_API_TOKEN（至少24字符），连接网页时使用同一令牌。')
        return 2
    sys.path.insert(0, str(root / 'src'))
    try:
        from visionscope.bootstrap import RuntimeConfig
        RuntimeConfig.from_env(root)
        import uvicorn
    except (ImportError, ValueError):
        print('运行配置未就绪。请按docs/service-api.md准备API依赖及模型／processor环境变量。')
        return 2
    if arguments.check:
        print('启动配置检查通过；未加载模型或启动服务。模型与材料可用性需由实际请求验证。')
        return 0
    os.environ['VISION_ROOT'] = str(root)
    print(f'本地网页与API：http://{HOST}:{PORT}；停止服务请按Ctrl+C。', flush=True)
    print('网页连接时输入本进程VISION_API_TOKEN对应令牌；健康接口只表示进程存活。', flush=True)
    try:
        uvicorn.run('visionscope.api.server:create_app', factory=True, host=HOST, port=PORT, workers=1)
    except KeyboardInterrupt:
        return 130
    except Exception:
        logging.exception('本地网页服务启动失败')
        return 1
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
