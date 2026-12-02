"""根据明确标签计算分层指标并汇总错误。

接收逐题输出和金标准，返回带分母的指标及分类结果。
区分证据覆盖、答案正确性、引用支持和技术失败。"""


def query_metrics(response: dict, expected: dict) -> dict:
    """评价显式标签；短语命中不标记为事实正确率，语义评分单独审核。"""
    text = response.get('answer', '')
    citations = {r['evidence_id'] for r in response.get('references', [])}
    required = set(expected.get('required_evidence_ids', []))
    usable = response.get('execution_status') in {'ok', 'degraded'}
    return {
        'execution_ok': usable,
        'status_correct': response.get('answer_status') == expected['answer_status'],
        'required_phrases_present': all(p in text for p in expected['required_phrases'])
            if usable and expected.get('required_phrases') else None,
        'forbidden_phrases_absent': all(p not in text for p in expected['forbidden_phrases'])
            if usable and expected.get('forbidden_phrases') else None,
        'required_citations_present': required <= citations if required else None,
        'semantic_support': None,
    }


def aggregate(rows: list[dict]) -> dict:
    """汇总自动检查并保留分母，不以文本匹配替代人工事实验收。"""
    return {key: {'count': len(values), 'rate': sum(values)/len(values) if values else None}
        for key in (rows[0]['metrics'] if rows else ())
        for values in [[r['metrics'][key] for r in rows if r['metrics'][key] is not None]]}
