"""结算利润（店铺 × 月）的计算版本：口径一变就升号。它拼进每行的内容摘要，版本不同 = 内容变了、
必须重写（照订单审核 calc_inputs.CALC_VERSION 的做法）。
表里的 calc_version 仍是每行自己的递增版本号。"""

from typing import Final

CALC_VERSION: Final = "2026-12-15.1"  # SP-2：无订单号 MCF 单列、审核状态归一、调整进计算
