"""协调问题规划、证据获取、工具执行与统一回答。

接收查询请求，返回答案、实际引用和可识别的技术错误。
统一控制快照、调用预算及补取轮次，不实现检索和计算算法。"""

from dataclasses import replace
from threading import BoundedSemaphore
from time import monotonic
from uuid import uuid4
import re

from visionscope.answering.assessment import SemanticAssessor
from visionscope.answering.citations import requirement_label
from visionscope.answering.generation import AnswerComposer
from visionscope.answering.planning import QueryPlanner
from visionscope.answering.policy import EvidencePolicy, semantic_targets
from visionscope.application.control import QueryControl
from visionscope.domain.calculations import TableRef, RequirementBinding
from visionscope.domain.context import EvidenceBudget, EvidenceImage
from visionscope.domain.evidence import UserImageSourceRef
from visionscope.domain.querying import QueryFault, QueryLimits, QueryRequest, QueryTrace
from visionscope.domain.responses import AnswerResponse, ErrorResponse, QueryResult
from visionscope.domain.retrieval import RankedRetrievalResult
from visionscope.domain.knowledge import DocumentNotReadyError
from visionscope.retrieval.hybrid import KeywordRetriever


class QueryWorkflow:
    """固定快照下运行有界问答，所有来源共用材料、判定和引用出口。"""

    def __init__(self, *, reader, retriever, ranker, expander, calculator, preparer,
                 model=None, images=None, web=None, artifacts=None,
                 limits: QueryLimits = QueryLimits(), budget: EvidenceBudget = EvidenceBudget(),
                 max_concurrent: int = 2):
        """注入业务组件及资源限制；不在构造函数中发起模型或网络请求。"""
        if type(max_concurrent) is not int or max_concurrent < 1:
            raise ValueError('Invalid query concurrency')
        self._reader, self._retriever, self._ranker, self._expander = reader, retriever, ranker, expander
        self._calculator, self._preparer, self._model = calculator, preparer, model
        self._images, self._web, self._artifacts = images, web, artifacts
        self._limits, self._budget, self._slots = limits, budget, BoundedSemaphore(max_concurrent)
        self._planner, self._composer = QueryPlanner(model), AnswerComposer(model)

    def _retrieve(self, question, snapshot, scope, image, control):
        """接真实检索/重排/关联，模型不可用时保留明确关键词降级轨迹。"""
        try:
            result = control.call('local', 'retrieval', lambda: self._retriever.retrieve(question, snapshot,
                access_scope=scope, query_image_asset_id=image.asset_id if image else None))
        except (OSError, RuntimeError) as error:
            if isinstance(error, QueryFault) and error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                raise
            control.warnings.append('DENSE_RETRIEVAL_UNAVAILABLE')
            result = control.call('local', 'retrieval.keyword_fallback', lambda: KeywordRetriever(self._reader).retrieve(
                question, snapshot, access_scope=scope))
        try:
            ranked = control.call('local', 'rerank', lambda: self._ranker.rank(question, result))
        except (OSError, RuntimeError) as error:
            if isinstance(error, QueryFault) and error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                raise
            control.warnings.append('RERANK_UNAVAILABLE')
            ranked = RankedRetrievalResult(result, (), tuple((c, 'reranker_unavailable') for c in result.candidates
                if c.chunk.retrieval_text.strip()), tuple(c for c in result.candidates
                if c.chunk.kind in {'image', 'table_image', 'region_image', 'page_image'}), None)
        return control.call('local', 'expand', lambda: self._expander.expand(ranked, snapshot, access_scope=scope))

    @staticmethod
    def _merge_retrieval(first, second):
        """合并同快照补取，不重复累加多轮分数；各轮名次保留原始含义。"""
        if first.ranked.initial.snapshot_id != second.ranked.initial.snapshot_id:
            raise ValueError('Supplement escaped the fixed snapshot')
        items = {}
        for candidate in (*first.ranked.initial.candidates, *second.ranked.initial.candidates):
            key = (candidate.chunk.build_id, candidate.chunk.chunk_id)
            if key in items and items[key].chunk != candidate.chunk:
                raise ValueError('Supplement changed original material')
            items.setdefault(key, candidate)
        initial = replace(first.ranked.initial, candidates=tuple(items.values()),
                          traces=first.ranked.initial.traces + second.ranked.initial.traces)
        def unique(values, key):
            found = {}
            for item in values:
                found.setdefault(key(item), item)
            return tuple(found.values())
        key = lambda c: (c.chunk.build_id, c.chunk.chunk_id)
        ranked = replace(first.ranked, initial=initial,
            text=unique((*first.ranked.text, *second.ranked.text), lambda c: key(c.candidate)),
            visual=unique((*first.ranked.visual, *second.ranked.visual), key),
            unscored_text=unique((*first.ranked.unscored_text, *second.ranked.unscored_text), lambda c: key(c[0])))
        related = unique((*first.added, *second.added), lambda c: (c.build_id, c.chunk_id))
        added = tuple(c for c in related if (c.build_id, c.chunk_id) not in items)[:first.profile.max_added_chunks]
        visible = set(items) | {(c.build_id, c.chunk_id) for c in added}
        links = tuple(link for link in (*first.links, *second.links)
                      if (link.related_build_id, link.related_chunk_id) in visible)
        return replace(first, ranked=ranked, added=added, links=links,
                       traces=first.traces + second.traces)

    def run(self, request: QueryRequest, *, access_scope: tuple[str, ...], owner_ref: str = '',
            cancelled=None) -> QueryResult:
        """执行一问并返回响应和轨迹，补取最多一轮、所有外部调用共用额度。

        Args:
            request: 明确问题、文档、联网模式和可选会话附图。
            access_scope: 可信入口提供的当前文档权限，不能用doc_ids替代。
            owner_ref: 查询图所属会话身份，由可信入口注入。
            cancelled: 可选threading.Event，在组件边界停止后续调用。

        Returns:
            QueryResult；业务缺证使用AnswerResponse，技术/访问错误使用ErrorResponse。
        """
        query_id = 'query_' + uuid4().hex
        control = QueryControl(self._limits, cancelled=cancelled)
        snapshot = plan = bundle = decision = None
        used_queries, supplemental_queries, acquired = [], [], False
        try:
            self._validate(request, access_scope)
            control.remaining()
            acquired = self._slots.acquire(blocking=False)
            if not acquired:
                raise QueryFault('QUERY_BUSY', '查询正在处理中，请稍后重试。', retryable=True)
            snapshot = control.call('local', 'snapshot', lambda: self._reader.open_snapshot(
                request.doc_ids, access_scope=access_scope))
            image = None
            if request.image_id:
                if self._images is None:
                    raise QueryFault('DEPENDENCY_UNAVAILABLE', '查询附图组件尚未配置。')
                image = self._images.get(request.image_id, owner_ref=owner_ref)
            # 来源开关来自明确请求；只依据上传资料的问法进一步收紧网络权限。
            only_local = re.search(r'(?:仅|只)(?:根据|依据)(?:上传|本地|这份文档|文档|文件)', request.question)
            mode = 'local_only' if only_local else request.source_mode
            plan = control.call('local', 'plan', lambda: self._planner.plan(request.question,
                source_mode=mode, control=control, budget=self._budget))
            expanded = self._retrieve(request.question, snapshot, access_scope, image, control)
            web_evidence = []

            def search(queries):
                if mode != 'web_allowed' or not queries:
                    return
                if self._web is None:
                    control.warnings.append('WEB_UNAVAILABLE')
                    return
                result = self._web.search(queries, source_mode=mode, control=control)
                used_queries.extend(result.queries)
                control.warnings.extend(result.warnings)
                known = {item.source.web_id for item in web_evidence}
                web_evidence.extend(item for item in result.evidence if item.source.web_id not in known)

            public_queries = request.public_queries or ((request.question,) if len(request.question) <= 200 else ())
            if mode == 'web_allowed' and (not snapshot.builds or request.public_queries
                    or any(word in request.question for word in ('最新', '联网', '网络', '公开资料'))):
                search(public_queries[:1])

            def prepare(previous=None, previous_decision=None):
                chunks = [c.chunk for c in expanded.ranked.initial.candidates] + list(expanded.added)
                refs = tuple(dict.fromkeys(TableRef(c.build_id, c.parent_table_id) for c in chunks if c.parent_table_id))
                tool = (control.call('local', 'tables', lambda: self._calculator.calculate(plan, snapshot,
                    refs, access_scope=access_scope)) if refs and plan.status == 'ready' else None)
                if tool and any(c.error_code == 'CROSS_TABLE_ALIGNMENT_REQUIRED' for c in tool.calculations):
                    # 只将已唯一选定的真实原格转成显式绑定；歧义表不能按上传顺序挑选。
                    bindings = tuple(RequirementBinding(item.requirement_id,
                        TableRef(item.matches[0].build_id, item.matches[0].table_id))
                        for item in tool.resolutions if item.status == 'ok' and len(item.matches) == 1)
                    if len(bindings) == len(plan.requirements):
                        tool = control.call('local', 'tables.bound', lambda: self._calculator.calculate(
                            plan, snapshot, refs, access_scope=access_scope, bindings=bindings))
                attached = (EvidenceImage('query_image_1', image.asset_id, (UserImageSourceRef(image.image_id),), True)
                            if image else None)
                material = control.call('local', 'prepare', lambda: self._preparer.prepare(plan, snapshot,
                    access_scope=access_scope, expanded=expanded, tool=tool, budget=self._budget,
                    previous=previous, web_evidence=tuple(web_evidence), query_image=attached))
                assessed = EvidencePolicy().assess(material)
                if previous is material and previous_decision is not None:
                    return material, previous_decision
                eligible = semantic_targets(material) and (material.groups or material.images)
                if eligible and plan.status != 'needs_clarification':
                    if self._model is None:
                        control.warnings.append('MODEL_UNAVAILABLE')
                    elif control.can_call('model'):
                        try:
                            assessed = SemanticAssessor(self._model).assess(material, control=control)
                        except QueryFault as error:
                            if error.code in {'QUERY_CANCELLED', 'QUERY_TIMEOUT'}:
                                raise
                            control.warnings.append(error.code)
                    else:
                        control.warnings.append('MODEL_BUDGET_EXHAUSTED')
                return material, assessed

            bundle, decision = prepare()
            # 已知冲突需呈现或澄清，不通过盲目追加资料挑选想要的数值。
            if (decision.status in {'partial', 'insufficient', 'uncertain'}
                    and plan.status != 'needs_clarification' and control.can_call('supplement')):
                missing = [index for index in (*decision.missing_operations, *decision.uncertain_operations)
                           if bundle.supports[index].reason in {'TOOL_INPUT_MISSING', 'no_verified_tool_evidence'}]
                local_query = None
                if missing and snapshot.builds:
                    operation = plan.operations[missing[0]]
                    local_query = ' '.join(requirement_label(plan, identity) for identity in operation.operand_ids)
                web_queries = tuple(q for q in public_queries if q not in used_queries)
                if local_query or (mode == 'web_allowed' and web_queries and self._web and control.can_call('search')):
                    control.call('supplement', 'supplement', lambda: None)
                    if local_query:
                        supplemental_queries.append(local_query)
                        extra = self._retrieve(local_query, snapshot, access_scope, image, control)
                        expanded = self._merge_retrieval(expanded, extra)
                    if mode == 'web_allowed' and web_queries and self._web and control.can_call('search'):
                        search(web_queries[:1])
                    bundle, decision = prepare(bundle, decision)
            control.remaining()
            response = control.call('local', 'respond', lambda: self._composer.respond(
                query_id, bundle, decision, control=control))
            # 技术故障且无任何可核实结论时，不能冒称原文没有答案。
            technical = any(code in {'MODEL_UNAVAILABLE', 'WEB_UNAVAILABLE', 'DENSE_RETRIEVAL_UNAVAILABLE',
                'RERANK_UNAVAILABLE', 'SERVICE_UNAVAILABLE', 'RATE_LIMITED', 'SERVICE_HTTP_ERROR'}
                or code.startswith(('MODEL_OUTPUT_', 'MODEL_EVIDENCE_', 'MODEL_CLAIMS_', 'WEB_HTTP_', 'WEB_RESPONSE_'))
                for code in control.warnings)
            if not response.claims and technical and plan.status != 'needs_clarification':
                raise QueryFault('DEPENDENCY_UNAVAILABLE', '查询组件未能完成可靠取证或回答。', retryable=True)
        except QueryFault as error:
            response = ErrorResponse(query_id, error.code, str(error), error.retryable)
        except PermissionError:
            response = ErrorResponse(query_id, 'ACCESS_DENIED', '当前范围内无法访问所选来源。')
        except DocumentNotReadyError:
            response = ErrorResponse(query_id, 'BUILD_NOT_READY', '所选文档尚无可查询构建。', True)
        except KeyError:
            response = ErrorResponse(query_id, 'SOURCE_NOT_FOUND', '所选来源不存在。')
        except ValueError:
            response = ErrorResponse(query_id, 'INVALID_REQUEST_OR_MATERIAL', '请求或材料不符合数据约定。')
        except (OSError, RuntimeError):
            response = ErrorResponse(query_id, 'QUERY_COMPONENT_FAILED', '查询组件执行失败。', True)
        finally:
            if acquired:
                self._slots.release()
        trace = QueryTrace(query_id, snapshot.snapshot_id if snapshot else None,
            bundle.bundle_id if bundle else None, bundle.revision if bundle else None,
            control.counts['model'], control.counts['search'], control.counts['fetch'], control.counts['supplement'],
            tuple(control.events), tuple(dict.fromkeys(control.warnings)), (monotonic() - control.started) * 1000,
            tuple(sorted(control.usage.items())), tuple(used_queries), tuple(supplemental_queries),
            tuple(item.build_id for item in snapshot.builds) if snapshot else (),
            tuple(item.evidence_id for item in (*bundle.groups, *bundle.images)) if bundle else (),
            decision.status if decision else None)
        result = QueryResult(response, trace)
        if self._artifacts:
            try:
                self._artifacts.save(result, request=request if isinstance(request, QueryRequest) else None,
                    snapshot=snapshot, plan=plan, bundle=bundle, decision=decision)
            except OSError:
                warnings = trace.warnings + ('TRACE_SAVE_FAILED',)
                response = replace(response, execution_status='degraded', technical_warnings=warnings) if isinstance(response, AnswerResponse) else response
                result = QueryResult(response, replace(trace, warnings=warnings))
        return result

    @staticmethod
    def _validate(request, scope):
        """查询范围与来源模式的入口校验，不将空doc_ids扩为全库。"""
        if (not isinstance(request, QueryRequest) or not isinstance(request.question, str)
                or not request.question.strip() or len(request.question) > 4000
                or request.source_mode not in {'local_only', 'web_allowed'}
                or not isinstance(request.doc_ids, tuple)
                or any(not isinstance(item, str) or not item for item in request.doc_ids)
                or len(set(request.doc_ids)) != len(request.doc_ids)
                or not isinstance(scope, tuple) or any(not isinstance(item, str) or not item for item in scope)
                or not isinstance(request.public_queries, tuple) or len(request.public_queries) > 2
                or any(not isinstance(q, str) or not 1 <= len(q.strip()) <= 200 for q in request.public_queries)
                or (request.image_id is not None and (not isinstance(request.image_id, str) or not request.image_id))
                or (request.source_mode == 'local_only' and not request.doc_ids and not request.image_id)):
            raise QueryFault('INVALID_REQUEST', '请提供有效问题及明确的文档、附图或联网范围。')
