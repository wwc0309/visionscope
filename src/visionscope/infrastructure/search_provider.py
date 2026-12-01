"""Tavily基础搜索适配，只请求摘要，不启用供应商生成答案或自动参数。"""

from visionscope.domain.web import SearchHit
from visionscope.domain.querying import QueryFault
from visionscope.infrastructure.http import request_json


class TavilySearchProvider:
    """将固定供应商返回转换为有限候选；凭据通过配置注入。"""

    def __init__(self, api_key: str, *, transport=request_json):
        """配置服务凭据与单次传输；不在初始化时发出网络请求。"""
        if not api_key:
            raise ValueError('Tavily API key is required')
        self._key, self._transport = api_key, transport

    def search(self, query: str, *, limit: int = 3, timeout: float):
        """返回最多limit个摘要候选，空结果与服务故障分开处理。"""
        if not query.strip() or type(limit) is not int or not 1 <= limit <= 3:
            raise ValueError('Invalid public search request')
        response = self._transport('https://api.tavily.com/search', {
            'query': query, 'search_depth': 'basic', 'max_results': limit,
            'include_answer': False, 'include_raw_content': False, 'include_images': False,
            'auto_parameters': False,
        }, headers={'Authorization': 'Bearer ' + self._key}, timeout=timeout)
        rows = response.get('results')
        if not isinstance(rows, list):
            raise QueryFault('WEB_RESPONSE_INVALID', '搜索服务返回格式无效。')
        result = []
        for row in rows[:limit]:
            if not isinstance(row, dict) or any(not isinstance(row.get(k), str) for k in ('url', 'title', 'content')):
                raise QueryFault('WEB_RESPONSE_INVALID', '搜索候选格式无效。')
            published = row.get('published_date')
            result.append(SearchHit(row['url'], row['title'], row['content'], published if isinstance(published, str) else None))
        return tuple(result)
