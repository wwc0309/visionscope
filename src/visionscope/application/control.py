"""查询共享额度、截止时间和取消控制。

在发起请求前记账，失败不返还额度。同步组件可检查取消与剩余时间，
不宣称能强制终止已在第三方库内部运行的本地推理。
"""

from threading import Event
from time import monotonic
from visionscope.domain.querying import QueryFault, QueryLimits, StageEvent


class QueryControl:
    """单个查询的调用账本，由所有模型、搜索和正文请求共享。"""

    def __init__(self, limits: QueryLimits, *, cancelled: Event | None = None):
        """创建单问计时与额度状态，可复用调用方提供的取消事件。"""
        self.limits, self.cancelled = limits, cancelled or Event()
        self.started = monotonic()
        self.counts = {key: 0 for key in ('model', 'search', 'fetch', 'supplement')}
        self.events, self.warnings, self.usage = [], [], {}

    def remaining(self) -> float:
        """返回剩余秒数；取消或超时后不得发起新外部调用。"""
        if self.cancelled.is_set():
            raise QueryFault('QUERY_CANCELLED', '查询已取消。')
        seconds = self.limits.timeout_seconds - (monotonic() - self.started)
        if seconds <= 0:
            raise QueryFault('QUERY_TIMEOUT', '查询达到时限。', retryable=True)
        return seconds

    def can_call(self, kind: str) -> bool:
        """检查剩余额度与时限，不消耗调用次数。"""
        self.remaining()
        name = 'supplements' if kind == 'supplement' else kind + '_calls'
        return self.counts[kind] < getattr(self.limits, name)

    def call(self, kind: str, stage: str, operation):
        """接收零参数组件调用，记录开始/失败/成功并返回组件结果。"""
        self.remaining()
        if kind != 'local':
            if not self.can_call(kind):
                raise QueryFault('BUDGET_EXHAUSTED', '本次查询的调用额度已用尽。')
            self.counts[kind] += 1
        started, status, code = monotonic(), 'ok', None
        try:
            result = operation()
            self.remaining()
            return result
        except Exception as error:
            status, code = 'failed', error.code if isinstance(error, QueryFault) else type(error).__name__
            raise
        finally:
            self.events.append(StageEvent(stage, kind, status, (monotonic() - started) * 1000, code))

    def add_usage(self, usage):
        """累加供应商报告的非负整数用量，不把未知用量填成测量值。"""
        for key, value in usage:
            if type(value) is int and value >= 0:
                self.usage[key] = max(self.usage.get(key, 0), value) if key.startswith('peak_') else self.usage.get(key, 0) + value
