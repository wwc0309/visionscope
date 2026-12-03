"""按需提供已构建的网页静态资源，页面与受保护API共用服务。"""

from pathlib import Path

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles


def mount_web(app: FastAPI, project_root: Path) -> bool:
    """在业务路由之后挂载frontend/dist；没有构建时保留纯API行为。

    只提供固定构建目录，不挂载工程根、运行材料或依赖目录。
    单页面根入口使用index.html，未知资源仍返回404，不回退到聊天页。
    """
    directory = Path(project_root) / 'frontend' / 'dist'
    if not (directory / 'index.html').is_file():
        return False
    app.mount('/', StaticFiles(directory=directory, html=True), name='web')
    return True
