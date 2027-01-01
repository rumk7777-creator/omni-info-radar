"""AI-02 全局日预算闸门（defaults.json `limits` 的本地实现）。

线程安全地把「调度前预留」落实为原子检查并扣减，防止批量粗筛/精析在一天内
超支。预算含重试与临时调查（由调用方按「1 主调用 + retry 上限」预留调用次数）。
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class BudgetLimits:
    """每日调用 / token 上限（与 defaults.json `limits` 对齐）。"""

    calls_per_day: int = 60
    input_tokens_per_day: int = 250_000
    output_tokens_per_day: int = 40_000

    @classmethod
    def from_mapping(cls, m: Mapping[str, object]) -> BudgetLimits:
        known = {
            "calls_per_day",
            "input_tokens_per_day",
            "output_tokens_per_day",
        }
        return cls(**{k: int(v) for k, v in m.items() if k in known})


class BudgetGate:
    """进程内全局日预算闸门。

    ``reserve`` 先校验再扣减；当任一维度（调用数 / 输入 token / 输出 token）
    超限时拒绝并返回 ``False``，调用方据此停止新调用并降级剩余条目。
    """

    def __init__(self, limits: BudgetLimits | None = None) -> None:
        self._limits = limits or BudgetLimits()
        self._lock = threading.Lock()
        self._used_calls = 0
        self._used_input = 0
        self._used_output = 0

    def reserve(
        self,
        *,
        calls: int = 1,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> bool:
        """原子预留一次调用及其预估 token。超限返回 ``False`` 且不扣减。"""
        with self._lock:
            if (
                self._used_calls + calls > self._limits.calls_per_day
                or self._used_input + input_tokens > self._limits.input_tokens_per_day
                or self._used_output + output_tokens > self._limits.output_tokens_per_day
            ):
                return False
            self._used_calls += calls
            self._used_input += input_tokens
            self._used_output += output_tokens
            return True

    def can_reserve(
        self,
        *,
        calls: int = 1,
        input_tokens: int = 0,
        output_tokens: int = 0,
    ) -> bool:
        """只校验不扣减（用于预估是否有足够余量）。"""
        with self._lock:
            return not (
                self._used_calls + calls > self._limits.calls_per_day
                or self._used_input + input_tokens > self._limits.input_tokens_per_day
                or self._used_output + output_tokens > self._limits.output_tokens_per_day
            )

    @property
    def limits(self) -> BudgetLimits:
        return self._limits

    @property
    def used_calls(self) -> int:
        with self._lock:
            return self._used_calls

    @property
    def used_input_tokens(self) -> int:
        with self._lock:
            return self._used_input

    @property
    def used_output_tokens(self) -> int:
        with self._lock:
            return self._used_output

    @property
    def exhausted(self) -> bool:
        """是否已到达任一上限（无法再预留最小单元：1 次调用）。"""
        return not self.can_reserve(calls=1)

    def snapshot(self) -> dict[str, int]:
        """返回当前已用量与上限，用于用量统计与汇报。"""
        with self._lock:
            return {
                "calls_used": self._used_calls,
                "calls_limit": self._limits.calls_per_day,
                "input_tokens_used": self._used_input,
                "input_tokens_limit": self._limits.input_tokens_per_day,
                "output_tokens_used": self._used_output,
                "output_tokens_limit": self._limits.output_tokens_per_day,
            }