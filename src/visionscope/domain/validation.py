"""规范文档的纯数据校验，供准备、存储和恢复共用。

只检查同构建身份、来源闭合与字符范围，不访问文件或数据库。
"""

from visionscope.domain.prepared import PreparedDocument
from visionscope.domain.evidence import DocumentSourceRef


def validate_prepared_structure(document: PreparedDocument) -> None:
    """接收完整准备材料；身份、引用或范围不一致时抛出ValueError。"""
    source = document.source
    if source.build_id != document.context.build_id:
        raise ValueError("Prepared source and context builds do not match")
    pages = {p.page_id: p for p in document.pages}
    if not pages:
        raise ValueError("Prepared document must contain at least one page")
    regions = {r.region_id: r for r in document.regions}
    tables = {t.table_id: t for t in document.tables}
    chunks = {c.chunk_id: c for c in document.chunks}
    transcripts = {t.region_id: t for t in document.transcriptions}
    if (len(pages) != len(document.pages) or len(regions) != len(document.regions)
            or len(tables) != len(document.tables) or len(chunks) != len(document.chunks)
            or len(transcripts) != len(document.transcriptions)):
        raise ValueError("Prepared identities must be unique")
    manifest = set(document.assets)
    if len(manifest) != len(document.assets):
        raise ValueError("Prepared resource manifest must be unique")
    if source.asset_id not in manifest or any(p.page_asset_id not in manifest for p in pages.values()):
        raise ValueError("Prepared manifest is missing source/page assets")
    for page in pages.values():
        if (page.doc_id, page.build_id) != (source.doc_id, source.build_id):
            raise ValueError("Page belongs to another document build")
    for region in regions.values():
        if region.page_id not in pages or region.asset_id not in manifest:
            raise ValueError("Region source or asset is missing")
        if region.parent_region_id is not None and region.parent_region_id not in regions:
            raise ValueError("Region parent is missing")
        if region.parent_region_id is not None and regions[region.parent_region_id].page_id != region.page_id:
            raise ValueError("Region parent belongs to another page")
    if transcripts.keys() - regions.keys():
        raise ValueError("Transcription source region is missing")
    cell_maps = {tid: {c.cell_id: c for c in table.cells} for tid, table in tables.items()}

    def validate_ref(ref: DocumentSourceRef) -> None:
        """校验文档/页/区域/表/格引用在本交付中闭合。"""
        if ((ref.doc_id, ref.build_id) != (source.doc_id, source.build_id) or ref.page_id not in pages
                or ref.page_number != pages[ref.page_id].page_number or ref.region_id not in regions
                or regions[ref.region_id].page_id != ref.page_id):
            raise ValueError("Reference is not closed within the document")
        if ref.table_id is not None and ref.table_id not in tables:
            raise ValueError("Referenced table is missing")
        if ref.cell_id is not None and (ref.table_id is None or ref.cell_id not in cell_maps[ref.table_id]):
            raise ValueError("Referenced cell is missing")

    for table in tables.values():
        if ((table.doc_id, table.build_id) != (source.doc_id, source.build_id)
                or set(table.page_ids) - pages.keys() or set(table.region_refs) - regions.keys()
                or set(table.crop_asset_ids) - manifest or len(cell_maps[table.table_id]) != len(table.cells)):
            raise ValueError("Table source identities or assets are invalid")
        for cell in table.cells:
            if cell.table_id != table.table_id or not cell.source_refs:
                raise ValueError("Cell owner or sources are invalid")
            for ref in cell.source_refs:
                validate_ref(ref)
                if ref.table_id != table.table_id or ref.cell_id != cell.cell_id:
                    raise ValueError("Cell source identity does not match")
    for chunk in chunks.values():
        if (chunk.doc_id, chunk.build_id) != (source.doc_id, source.build_id) or chunk.page_id not in pages:
            raise ValueError("Chunk belongs to another document build")
        if set(chunk.asset_ids) - manifest or not chunk.source_refs:
            raise ValueError("Chunk assets or references are missing")
        if chunk.parent_table_id is not None and chunk.parent_table_id not in tables:
            raise ValueError("Chunk table source is missing")
        if chunk.primary_region_id is not None and chunk.primary_region_id not in regions:
            raise ValueError("Chunk primary region is missing")
        if chunk.primary_region_id is not None and regions[chunk.primary_region_id].page_id != chunk.page_id:
            raise ValueError("Chunk primary region belongs to another page")
        for ref in chunk.source_refs:
            validate_ref(ref)
        if chunk.text_range is not None:
            rid = chunk.primary_region_id
            if rid is None:
                raise ValueError("Text range requires a primary region")
            original = transcripts[rid].selected_text if rid in transcripts else regions[rid].text
            start, end = chunk.text_range
            if original is None or not 0 <= start < end <= len(original):
                raise ValueError("Chunk character range is outside selected text")
    for association in document.associations:
        if association.source_region_id not in regions or association.target_region_id not in regions:
            raise ValueError("Association source is missing")
        if regions[association.source_region_id].page_id != regions[association.target_region_id].page_id:
            raise ValueError("Region association crosses pages")
    for rid, refs in document.title_sources:
        if rid not in regions:
            raise ValueError("Title context target is missing")
        for ref in refs:
            validate_ref(ref)
    if len({g.grid_id for g in document.candidate_grids}) != len(document.candidate_grids):
        raise ValueError("Candidate grid identities must be unique")
    for grid in document.candidate_grids:
        if (grid.region_id not in regions or grid.page_id != regions[grid.region_id].page_id
                or grid.asset_id not in manifest):
            raise ValueError("Candidate grid source is missing")
    for relation in document.continuations:
        if relation.previous_table_id not in tables or relation.next_table_id not in tables:
            raise ValueError("Continuation table source is missing")
