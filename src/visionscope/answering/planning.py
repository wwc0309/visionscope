"""将问题整理为可校验的证据需求与受支持操作。

接收问题、来源限制和附图角色，输出查询计划及歧义信息。
规划仅提出需要核实的字段，不将模型推测写成文档事实。
当前以可解释规则处理明确查值/多指标查值与有方向的差额，
其他问法保留待规划状态，后续可接受限模型规划。
"""

import re

from visionscope.domain.planning import (
    EvidenceRequirement, PlannedOperation, QueryPlan, TextMention, validate_query_plan,
)


_ALIASES = {"营收": "营业收入", "营业收入": "营业收入", "净利润": "净利润", "收入": "收入",
            "重量": "重量", "质量": "质量", "额定功率": "额定功率", "功率": "功率",
            "电压": "电压", "售价": "售价", "成本": "成本", "温度": "温度", "容量": "容量"}
_PERIOD_CORE = (
    r"(?:(?:19|20)\d{2}年)?第[一二三四1234]季度"
    r"|(?:19|20)\d{2}年度?|去年|前年|今年|明年|上年度|本年度|上年|上季度|本季度"
)
_PERIOD_END = re.compile(rf"(?:{_PERIOD_CORE})$")
_PERIOD_START = re.compile(rf"^(?:{_PERIOD_CORE})")
_RELATIVE_PERIODS = frozenset({
    "去年", "前年", "今年", "明年", "上年度", "本年度", "上年", "上季度", "本季度",
})
_LOOKUP_END = re.compile(r"(?:是多少|是什么|为多少|多少)(?P<unit>万元|亿元|元|千克|公斤|克|kg|g|W|瓦)?[？?。！!\s]*$")
_DIFFERENCE_END = re.compile(r"(?P<direction>增加|增长|多|减少|降低|少)(?:了)?多少(?P<unit>万元|亿元|元|千克|公斤|克|kg|g|W|瓦)?[？?。！!\s]*$")
_RATE_END = re.compile(r"(?P<direction>增长率|增长幅度|增幅|下降率|降幅|增长了?百分之几|增加了?百分之几|减少了?百分之几|降低了?百分之几)(?:是多少|为多少|多少)?[？?。！!\s]*$")
_POINT_END = re.compile(r"(?P<direction>增加|提高|上升|多|减少|降低|下降|少)(?:了)?多少(?:个)?百分点[？?。！!\s]*$")


def _mention(question: str, start: int, end: int) -> TextMention:
    """去除选择条件两端空白并保留原始字符位置。"""
    while start < end and question[start].isspace():
        start += 1
    while end > start and question[end - 1].isspace():
        end -= 1
    if start == end:
        raise ValueError("Empty selector")
    return TextMention(question[start:end], start, end)


def _target(question: str, start: int, end: int) -> tuple:
    """从明确目标首部或尾部提取原始时期；不推断缺省年份或指代对象。"""
    target = _mention(question, start, end)
    period_match = _PERIOD_END.search(target.text)
    if period_match:
        period = _mention(question, target.start + period_match.start(), target.end)
        subject_end = period.start
        while subject_end > target.start and (question[subject_end - 1].isspace() or question[subject_end - 1] == "的"):
            subject_end -= 1
        subject = _mention(question, target.start, subject_end) if subject_end > target.start else None
        return subject, period
    period_match = _PERIOD_START.match(target.text)
    if period_match:
        period = _mention(question, target.start, target.start + period_match.end())
        subject_start = period.end
        while subject_start < target.end and (question[subject_start].isspace() or question[subject_start] == "的"):
            subject_start += 1
        subject = _mention(question, subject_start, target.end) if subject_start < target.end else None
        return subject, period
    return target, None


def _metric_parts(question: str, start: int, end: int) -> tuple:
    """优先显式“对象的指标”，否则仅按声明指标词表匹配尾部。"""
    text = question[start:end]
    if "的" in text:
        separator = text.rfind("的")
        return start, start + separator, start + separator + 1, end
    names = "|".join(re.escape(m) for m in sorted(_ALIASES, key=len, reverse=True))
    match = re.search(r"(?:" + names + r")(?:(?:和|及|、|与)(?:" + names + r"))*$", text)
    if match:
        return start, start + match.start(), start + match.start(), end
    raise ValueError("Metric needs an explicit delimiter or known alias")


class RuleQueryPlanner:
    """为明确问法生成可追溯计划，未知/歧义保留状态供后续处理。"""

    def plan(self, question: str, *, source_mode: str = "local_only") -> QueryPlan:
        """提取原文需求和查值/差额操作，不读取文档或直接计算。

        Args:
            question: 原始非空文字问题。
            source_mode: 由应用层明确选择，问题中出现“联网”不改变此值。

        Returns:
            ready、needs_planning或needs_clarification计划。ready只表示
            需求可解释，所有操作数仍待资料核验。

        Raises:
            ValueError: 问题或来源模式非法。
        """
        if not isinstance(question, str) or not question.strip() or source_mode not in {"local_only", "web_allowed"}:
            raise ValueError("A question and valid source mode are required")
        requirements, operations, issues = [], [], []
        status = "ready"
        start = len(question) - len(question.lstrip())
        for prefix in ("请问", "请查询", "查询"):
            if question[start:].startswith(prefix):
                start += len(prefix)
                break

        def add(target_start, target_end, metric, unit=None):
            subject, period = _target(question, target_start, target_end)
            target_text = question[target_start:target_end]
            if re.search(r"和|与|、|或者|还是|这|那|它|分别|相比", target_text):
                issues.append("ambiguous_target")
            if period and period.text in _RELATIVE_PERIODS:
                issues.append("relative_period_requires_context")
            requirement = EvidenceRequirement("requirement_" + str(len(requirements) + 1), subject, metric,
                _ALIASES.get(metric.text, metric.text), period, unit)
            requirements.append(requirement)
            return requirement.requirement_id

        try:
            aggregate = re.fullmatch(r"(?P<targets>.+?)的(?P<metric>.+?)(?P<operation>合计|平均值|最大值|最小值)(?:是多少|为多少|多少)(?P<unit>万元|亿元|元|千克|公斤|克|kg|g|W|瓦)?[？?。！!\s]*", question[start:])
            difference = _DIFFERENCE_END.search(question)
            rate = _RATE_END.search(question)
            points = _POINT_END.search(question)
            comparison = points or rate or difference
            ratio = re.fullmatch(r"(?P<left>.+?)(?P<join>是|占)(?P<right>.+?)(?:的)?(?P<output>多少倍|几倍|百分之几|多少%)[？?。！!\s]*", question[start:])
            lookup = _LOOKUP_END.search(question)
            if ratio:
                ls, le = start + ratio.start("left"), start + ratio.end("left")
                ts, te, ms, me = _metric_parts(question, ls, le)
                metric = _mention(question, ms, me)
                left_id = add(ts, te, metric)
                rs, re_ = start + ratio.start("right"), start + ratio.end("right")
                while re_ > rs and (question[re_-1].isspace() or question[re_-1] == "的"):
                    re_ -= 1
                try:
                    rts, rte, rms, rme = _metric_parts(question, rs, re_)
                    right_metric = _mention(question, rms, rme)
                    if rts == rte and ratio.group("join") == "占":
                        left = requirements[0]
                        right_id = "requirement_2"
                        requirements.append(EvidenceRequirement(right_id,left.subject,right_metric,
                            _ALIASES.get(right_metric.text,right_metric.text),left.period))
                    else:
                        right_id = add(rts,rte,right_metric)
                except ValueError:
                    if ratio.group("join") == "占":
                        raise ValueError("Ratio denominator needs an explicit known metric")
                    right_id = add(rs,re_,metric)
                output_unit = "%" if ratio.group("output") in {"百分之几","多少%"} else "倍"
                operations.append(PlannedOperation("ratio",(left_id,right_id),result_unit=output_unit))
            elif aggregate:
                metric = _mention(question, start + aggregate.start("metric"), start + aggregate.end("metric"))
                if re.search(r"合计|总计|平均|最大|最小|和|及|、|与", metric.text):
                    raise ValueError("Aggregate needs one explicit non-rate metric")
                targets = aggregate.group("targets")
                pieces = list(re.finditer(r"[^和及、与]+", targets))
                if len(pieces) < 2 or len({p.group().strip() for p in pieces}) != len(pieces):
                    raise ValueError("Aggregate needs an explicit nonduplicate target list")
                unit = _mention(question, start + aggregate.start("unit"), start + aggregate.end("unit")) if aggregate.group("unit") else None
                operands = tuple(add(start + p.start(), start + p.end(), metric, unit) for p in pieces)
                operation = {"合计":"sum", "平均值":"average", "最大值":"max", "最小值":"min"}[aggregate.group("operation")]
                operations.append(PlannedOperation(operation, operands))
            elif comparison:
                body_end = comparison.start()
                separators = list(re.finditer(r"比|较", question[start:body_end]))
                if len(separators) != 1:
                    raise ValueError("Difference needs exactly one comparison separator")
                separator = start + separators[0].start()
                ts, te, ms, me = _metric_parts(question, start, separator)
                metric = _mention(question, ms, me)
                right_start, right_end = separator + 1, body_end
                right_metric = metric
                try:
                    rs, re_, rms, rme = _metric_parts(question, right_start, right_end)
                    right_metric = _mention(question, rms, rme)
                    right_start, right_end = rs, re_
                    if _ALIASES.get(right_metric.text, right_metric.text) != _ALIASES.get(metric.text, metric.text):
                        issues.append("comparison_metric_mismatch")
                except ValueError:
                    pass
                if re.search(r"百分|倍|原因|为什么|合计|平均|总计|和|、", metric.text) or (not rate and not points and "率" in metric.text):
                    raise ValueError("Comparison metric is not a simple difference")
                unit = _mention(question, *difference.span("unit")) if comparison is difference and difference.group("unit") else None
                left_id = add(ts, te, metric, unit)
                right_id = add(right_start, right_end, right_metric, unit)
                left, right_req = requirements
                target_value = lambda r: (r.subject.text if r.subject else None, r.period.text if r.period else None)
                if target_value(left) == target_value(right_req):
                    issues.append("same_comparison_target")
                periods = [r.period.text if r.period else "" for r in requirements]
                if sum(bool(re.search(r"\d{4}年", p)) for p in periods) == 1:
                    issues.append("comparison_year_requires_context")
                direction = comparison.group("direction")
                if rate:
                    operation = "decrease_rate" if direction.startswith(("下降","降幅","减少","降低")) else "growth_rate"
                    operations.append(PlannedOperation(operation,(left_id,right_id),result_unit="%"))
                else:
                    order = (right_id,left_id) if direction in {"少","减少","降低","下降"} else (left_id,right_id)
                    operations.append(PlannedOperation("percentage_points" if points else "difference",order,
                        result_unit="百分点" if points else None))
            elif lookup:
                ts, te, ms, me = _metric_parts(question, start, lookup.start())
                metric_text = question[ms:me]
                if re.search(r"为什么|原因|合计|总计|平均|增长率|差额|之差|最大|最小|最高|最低", metric_text):
                    raise ValueError("Lookup contains an unsupported operation")
                if metric_text.startswith(("和", "及", "、", "与")) or metric_text.endswith(("和", "及", "、", "与")):
                    raise ValueError("Incomplete metric enumeration")
                pieces = list(re.finditer(r"[^和及、与]+", metric_text))
                if len(pieces) > 1 and any(p.group().strip() not in _ALIASES for p in pieces):
                    raise ValueError("Unknown compound metric needs semantic planning")
                unit = _mention(question, *lookup.span("unit")) if lookup.group("unit") else None
                for piece in pieces:
                    metric = _mention(question, ms + piece.start(), ms + piece.end())
                    key = add(ts, te, metric, unit)
                    operations.append(PlannedOperation("lookup", (key,)))
            else:
                raise ValueError("Question needs semantic planning")
            if not operations:
                raise ValueError("No explicit requirements")
            status = "needs_clarification" if issues else "ready"
        except ValueError:
            requirements, operations = [], []
            issues, status = ["unsupported_or_ambiguous_question"], "needs_planning"
        plan = QueryPlan(question, source_mode, tuple(requirements), tuple(operations), status,
                         tuple(dict.fromkeys(issues)), "explicit-rules-v1")
        validate_query_plan(plan)
        return plan


class QueryPlanner:
    """规则优先，未知结构按需请求受限模型；开放问题仍可交语义回答。"""

    def __init__(self, model=None):
        """复用模型端口，不在规划阶段读取文档或推断资料数值。"""
        self._rules, self._model = RuleQueryPlanner(), model

    def plan(self, question: str, *, source_mode: str, control, budget):
        """返回校验过的原文需求/白名单操作，失败保留规则计划并记警告。"""
        import json
        from dataclasses import asdict
        from visionscope.domain.querying import QueryFault
        from visionscope.infrastructure.chat_model import read_model_json
        from visionscope.infrastructure.prepared_codec import decode_record
        plan = self._rules.plan(question, source_mode=source_mode)
        if plan.status != 'needs_planning' or self._model is None or not control.can_call('model'):
            return plan
        payload = json.dumps({
            'question': question, 'source_mode': source_mode, 'schema_example': asdict(plan),
            'field_rules': 'requirements: requirement_id, subject/metric/period/requested_unit为{text,start,end}原文位置或null；'
                           'canonical_metric为实际指标。operations含operation/operand_ids/collection_scope/result_unit。'
                           '不能明确算子时保留空requirements/operations和needs_planning；不可捏造选择条件。',
            'allowed_operations': ['lookup', 'difference', 'sum', 'average', 'min', 'max', 'ratio',
                                   'growth_rate', 'decrease_rate', 'percentage_points'],
        }, ensure_ascii=False)
        try:
            reply = self._model.complete('plan', payload, (), control=control, budget=budget)
            candidate = decode_record(json.dumps(read_model_json(reply), ensure_ascii=False), QueryPlan)
            validate_query_plan(candidate)
            if candidate.question != question or candidate.source_mode != source_mode:
                raise ValueError('Model changed the user request')
            return candidate
        except (QueryFault, ValueError) as error:
            if isinstance(error, QueryFault) and error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                raise
            control.warnings.append(error.code if isinstance(error, QueryFault) else 'MODEL_PLAN_INVALID')
            return plan
