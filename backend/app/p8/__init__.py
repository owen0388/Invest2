"""P8 展示层：只读快照、只读 API、影子运行账本。

边界：本包**不产生任何新信号**，只把既有 Layer 2~5 产物整理成可展示视图；
所有写入仅限 ``data/research/p8_*`` 新表与 ``shadow_signal_log`` 追加。
"""

from __future__ import annotations

__all__ = ["snapshot", "rules", "views", "api", "shadow", "discipline"]
