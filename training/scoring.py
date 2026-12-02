"""分开评价模型输出格式、引用及有显式标注的事实。

输入为原始生成文本和冻结案例，输出诊断指标。数值指标只适用于
已标注主体、指标、数值和单位的案例，不替代开放文本的语义审核。
"""

import json
import re
from decimal import Decimal


def validate_fact(fact: dict, evidence_ids: list) -> None:
    """校验人工标量标注及正数换算因子，拒绝无法评分的隐式格式。"""
    if not isinstance(fact, dict) or not isinstance(fact.get('subject'), str) or not fact['subject'].strip():
        raise ValueError('Fact subject must be explicit')
    for key in ('metric_aliases', 'unit_aliases', 'evidence_ids'):
        if (not isinstance(fact.get(key), list) or not fact[key]
                or any(not isinstance(x, str) or not x.strip() for x in fact[key])):
            raise ValueError('Fact aliases and evidence IDs must be nonempty string lists')
    if set(fact['evidence_ids']) - set(evidence_ids) or not Decimal(str(fact['value'])).is_finite():
        raise ValueError('Invalid fact references or scalar')
    for key in ('unit_scales', 'unit_divisors'):
        values = fact.get(key, {})
        if not isinstance(values, dict) or set(values) - set(fact['unit_aliases']):
            raise ValueError('Unit conversion must use declared aliases')
        if any(not Decimal(str(x)).is_finite() or Decimal(str(x)) <= 0 for x in values.values()):
            raise ValueError('Unit factors must be finite and positive')


def parse_object(text: str) -> dict:
    """严格解析单个对象；拒绝重复键、非有限数字及Markdown围栏。"""
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('Duplicate JSON key')
            result[key] = value
        return result
    value = json.loads(text, object_pairs_hook=pairs,
        parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Non-finite JSON')))
    if not isinstance(value, dict):
        raise ValueError('An object is required')
    return value


def diagnose(text: str, record: dict) -> dict:
    """独立计算语法/字段、引用存在性、逐字引用及标注事实正确性。

    None表示指标不适用或无法独立判定，不能在汇总时当作正确答案。
    引用存在仅检查ID；证据是否支持结论仍需语义核对。
    """
    result = dict(json_syntax=False, schema_valid=False, citation_ids_valid=None,
                  quote_valid=None, status_exact=None, numeric_fact_correct=None,
                  unit_correct=None, missing_exact=None, semantic_support=None)
    try:
        value = parse_object(text)
        result['json_syntax'] = True
        if record.get('task', 'generate') == 'assess':
            findings = value['findings']
            valid = (set(value) == {'findings'} and isinstance(findings, list)
                and len(findings) == 1 and all(isinstance(f, dict)
                and set(f) in ({'target', 'status', 'evidence_ids', 'quotes'},
                               {'target', 'status', 'evidence_ids', 'quotes', 'missing'})
                and f['target'] == 'question'
                and f['status'] in {'supported', 'partial', 'missing', 'conflict', 'uncertain'}
                and isinstance(f.get('missing', []), list)
                and all(isinstance(x, str) and x.strip() for x in f.get('missing', []))
                and (bool(f.get('missing')) if f['status'] == 'partial' else not f.get('missing'))
                and isinstance(f['evidence_ids'], list)
                and all(isinstance(x, str) for x in f['evidence_ids'])
                and len(set(f['evidence_ids'])) == len(f['evidence_ids'])
                and (f['status'] not in {'supported', 'partial', 'conflict'} or bool(f['evidence_ids']))
                and isinstance(f['quotes'], list) for f in findings))
            result['schema_valid'] = bool(valid)
            if not valid:
                return result
            result['citation_ids_valid'] = all(set(f['evidence_ids']) <= set(record['evidence_ids']) for f in findings)
            result['status_exact'] = [f['status'] for f in findings] == [f['status'] for f in json.loads(record['answer'])['findings']]
            result['missing_exact'] = [sorted(f.get('missing', [])) for f in findings] == [
                sorted(f.get('missing', [])) for f in json.loads(record['answer'])['findings']]
            evidence = record.get('visible_evidence', {})
            result['quote_valid'] = all(
                all(isinstance(q, dict) and set(q) == {'evidence_id', 'quote'}
                    and q['evidence_id'] in f['evidence_ids'] and isinstance(q['quote'], str)
                    and (q['quote'] == '' if evidence.get(q['evidence_id']) is None else
                         bool(q['quote']) and q['quote'] in evidence[q['evidence_id']]) for q in f['quotes'])
                and (f['status'] not in {'supported', 'partial', 'conflict'} or
                     {q['evidence_id'] for q in f['quotes']} == set(f['evidence_ids'])) for f in findings)
        else:
            claims = value['claims']
            valid = (set(value) == {'claims'} and isinstance(claims, list) and 1 <= len(claims) <= 16
                and all(isinstance(c, dict) and set(c) == {'target', 'text', 'evidence_ids'}
                    and c['target'] == 'question' and isinstance(c['text'], str) and bool(c['text'].strip())
                    and isinstance(c['evidence_ids'], list) and bool(c['evidence_ids'])
                    and all(isinstance(x, str) for x in c['evidence_ids'])
                    and len(set(c['evidence_ids'])) == len(c['evidence_ids']) for c in claims))
            result['schema_valid'] = bool(valid)
            # Citation syntax/existence is independent from target/schema validation.
            if isinstance(claims, list) and claims and all(isinstance(c, dict)
                    and isinstance(c.get('evidence_ids'), list) and c['evidence_ids']
                    and all(isinstance(x, str) for x in c['evidence_ids']) for c in claims):
                result['citation_ids_valid'] = all(set(c['evidence_ids']) <= set(record['evidence_ids']) for c in claims)
            facts = record.get('facts', [])
            if valid and facts:
                # A bounded scalar-lookup scorer; no equation or causal inference.
                units, numbers = [], []
                for fact in facts:
                    matches = [c for c in claims if fact['subject'] in c['text']
                        and any(label in c['text'] for label in fact['metric_aliases'])
                        and set(fact['evidence_ids']) <= set(c['evidence_ids'])]
                    if any(re.search(r'不为|不是|并非|不等于|无法|未知|未提供|不正确', c['text']) for c in matches):
                        # Negation and uncertainty require semantic review rather
                        # than treating a coincidentally present number as true.
                        return result
                    found = []
                    for c in matches:
                        aliases = '|'.join(re.escape(u) for u in sorted(fact['unit_aliases'], key=len, reverse=True))
                        for v, u in re.findall(r'(?<![\d.])([-+]?\d+(?:\.\d+)?)\s*(' + aliases + r')(?![A-Za-z])', c['text']):
                            scale = Decimal(str(fact.get('unit_scales', {}).get(u, 1)))
                            divisor = Decimal(str(fact.get('unit_divisors', {}).get(u, 1)))
                            found.append((Decimal(v) * scale / divisor, u))
                    numbers.append(bool(found) and all(v == Decimal(str(fact['value'])) for v, _ in found))
                    units.append(bool(found))
                result['numeric_fact_correct'] = all(numbers) and len(claims) == len(facts)
                result['unit_correct'] = all(units) and len(claims) == len(facts)
    except (ValueError, KeyError, TypeError, ArithmeticError):
        pass
    return result


def summarize(rows: list[dict]) -> dict:
    """按适用样本汇总并同时报告分母，不混淆不适用与零分。"""
    keys = tuple(rows[0]['diagnostics']) if rows else ()
    return {key: {'count': len(values), 'rate': sum(values)/len(values) if values else None}
        for key in keys for values in [[r['diagnostics'][key] for r in rows if r['diagnostics'][key] is not None]]}
