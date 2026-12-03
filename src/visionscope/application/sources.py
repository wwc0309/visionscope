"""按查询与文档访问范围解析答案引用。

接收不透明的来源标识，返回可展示的原页、区域或派生依据。
读取遵循固定来源身份，不接受客户端指定任意本地路径。"""

from visionscope.domain.evidence import DocumentSourceRef, UserImageSourceRef, WebSourceRef
from visionscope.infrastructure.http import public_url


class SourceService:
    """按实际来源类型解析已授权资源，返回值供可信入口组织展示。"""

    def __init__(self, reader, prepared, images, assets):
        """绑定同知识库的受限读取和会话图片存储。"""
        self._reader, self._prepared, self._images, self._assets = reader, prepared, images, assets

    def resolve(self, reference, *, snapshot=None, access_scope=(), owner_ref='', view='source'):
        """文档返回页/区域图路径，用户图重检会话，网页仅返回公开URL。

        返回的本地Path仅供API流式响应，不直接写入公开答案或JSON。
        来源显示位置沿用reference，不把任意外部路径交给文件读取器。
        view为source时保留既有区域优先行为，page时返回同一引用的整页图。
        两种视图均校验引用的页、区域和固定快照，不扩大可访问文档范围。
        """
        if view not in {'source', 'page'}:
            raise ValueError('Unsupported source view')
        if isinstance(reference, DocumentSourceRef):
            if snapshot is None:
                raise PermissionError('A registered document snapshot is required')
            self._reader.validate_snapshot(snapshot, access_scope, reference.build_id)
            document = self._prepared.load(reference.build_id)
            page = next((p for p in document.pages if p.page_id == reference.page_id), None)
            if (reference.doc_id != document.source.doc_id or page is None
                    or reference.page_number != page.page_number):
                raise PermissionError('Source identity differs from the document page')
            asset = page.page_asset_id
            if reference.region_id:
                region = next((r for r in document.regions if r.region_id == reference.region_id
                               and r.page_id == page.page_id), None)
                if region is None:
                    raise KeyError('Source region is missing')
                if view == 'source':
                    asset = region.asset_id
            return self._reader.resolve_asset(snapshot, asset, access_scope=access_scope)
        if isinstance(reference, UserImageSourceRef):
            image = self._images.get(reference.image_id, owner_ref=owner_ref)
            return self._assets.get_path(image.asset_id)
        if isinstance(reference, WebSourceRef):
            return public_url(reference.url)
        raise ValueError('Unsupported source reference')
