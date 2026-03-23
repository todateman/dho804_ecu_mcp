"""
dho804_ecu_mcp — DHO804オシロスコープ ECU信号タイミング測定 MCP サーバー

UNOR4_Chtbi-T_EFI の処理遅れ確認に特化した Claude Code 用 MCP サーバー。
DHO804 を VISA (LAN/USB) 経由で制御し、ECUソースコードの理論値と比較して評価する。

使用方法 (Claude Code の .mcp.json):
  {
    "mcpServers": {
      "dho804_ecu": {
                "command": "uv",
                "args": ["run", "-m", "dho804_ecu_mcp.server"],
        "env": { "DHO804_ADDRESS": "TCPIP::192.168.1.100::INSTR" }
      }
    }
  }
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from contextlib import asynccontextmanager
from typing import Any, Optional

from mcp.server.fastmcp import FastMCP, Context
from pydantic import BaseModel, Field, ConfigDict

from .oscilloscope import DHO804
from .evaluator import evaluate
from .ecu_config import CHANNEL_MAP, DEFAULT_MAP, Thresholds

# ── サーバー初期化 ────────────────────────────────────────

_osc = DHO804()  # シングルトン接続オブジェクト


@asynccontextmanager
async def lifespan(app):
    """サーバー起動時に環境変数 DHO804_ADDRESS が設定されていれば自動接続"""
    addr = os.environ.get("DHO804_ADDRESS", "")
    if addr:
        try:
            idn = await asyncio.to_thread(_osc.connect, addr)
            print(f"[dho804_ecu_mcp] 自動接続成功: {idn}", flush=True)
        except Exception as e:
            print(f"[dho804_ecu_mcp] 自動接続失敗 ({addr}): {e}", flush=True)
    yield
    _osc.disconnect()


mcp = FastMCP("dho804_ecu_mcp", lifespan=lifespan)


# ════════════════════════════════════════════════════════════
# Tool 1: dho804_connect
# ════════════════════════════════════════════════════════════

class ConnectInput(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")
    address: str = Field(
        ...,
        description=(
            "VISA接続アドレス。例: "
            "'TCPIP::192.168.1.100::INSTR' (LAN) または "
            "'USB0::0x1AB1::0x0515::XXXXXXXX::INSTR' (USB)"
        ),
        min_length=5,
    )
    timeout_ms: int = Field(
        default=15000,
        description="タイムアウト [ms]",
        ge=1000,
        le=60000,
    )


@mcp.tool(
    name="dho804_connect",
    annotations={
        "title": "DHO804 接続",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def dho804_connect(params: ConnectInput, ctx: Context) -> str:
    """DHO804オシロスコープに VISA接続する。

    最初に必ず呼び出す。環境変数 DHO804_ADDRESS で事前接続も可能。

    Args:
        params (ConnectInput):
            - address (str): VISA接続アドレス
            - timeout_ms (int): タイムアウト ms (デフォルト 15000)

    Returns:
        str: JSON {"status": "connected", "idn": "...", "address": "..."}
    """
    await ctx.report_progress(0.2, 1.0, "接続中...")
    try:
        idn = await asyncio.to_thread(_osc.connect, params.address, params.timeout_ms)
        await ctx.report_progress(1.0, 1.0, "接続完了")
        return json.dumps({"status": "connected", "idn": idn, "address": params.address})
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e),
                           "hint": "IPアドレスを確認 / オシロ側で Utility>Setup>LAN を確認"})


# ════════════════════════════════════════════════════════════
# Tool 2: dho804_setup_ecu
# ════════════════════════════════════════════════════════════

class SetupInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timebase: str = Field(
        default="wide",
        description="'wide' (5ms/div, 全体確認) または 'zoom' (20μs/div, 処理遅れ拡大)",
        pattern=r"^(wide|zoom)$",
    )
    stat_count: int = Field(
        default=300,
        description="統計サンプル数 (2〜100000)。回転数 × 秒数 で考える (3000rpm=3000/s)",
        ge=2,
        le=100000,
    )


@mcp.tool(
    name="dho804_setup_ecu",
    annotations={
        "title": "ECU測定セットアップ",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def dho804_setup_ecu(params: SetupInput, ctx: Context) -> str:
    """ECU信号測定用にオシロスコープを設定する。

    チャンネル割り当て:
      CH1=NE_Z_IN(pin9, トリガ基準), CH2=G_IN(pin5),
      CH3=INJ_OUT(A0,LOW=ON), CH4=IGN_OUT(A1,LOW=ON)
    
    全チャンネル 1V/div, DC結合, BWリミットOFF, オフセット1.65V。
    トリガ: CH1 立ち上がりエッジ 1.65V。

    Args:
        params (SetupInput):
            - timebase (str): 'wide' または 'zoom'
            - stat_count (int): 統計サンプル数

    Returns:
        str: JSON {"status": "ok", "config": {...}, "channel_map": {...}}
    """
    await ctx.report_progress(0.1, 1.0, "チャンネル設定中...")
    try:
        cfg = await asyncio.to_thread(_osc.setup_ecu, params.timebase, params.stat_count)
        await ctx.report_progress(1.0, 1.0, "設定完了")
        return json.dumps({
            "status": "ok",
            "config": cfg,
            "channel_map": CHANNEL_MAP,
        })
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})


# ════════════════════════════════════════════════════════════
# Tool 3: dho804_set_timebase
# ════════════════════════════════════════════════════════════

class TimbaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    timebase: str = Field(
        ...,
        description="'wide' (5ms/div) または 'zoom' (20μs/div)",
        pattern=r"^(wide|zoom)$",
    )


@mcp.tool(
    name="dho804_set_timebase",
    annotations={
        "title": "タイムベース切り替え",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def dho804_set_timebase(params: TimbaseInput, ctx: Context) -> str:
    """タイムベースのみ切り替える (setup_ecu 後に使用)。

    - wide (5ms/div): クランク周期・INJ/IGN全体を確認
    - zoom (20μs/div): NE_Z↑→INJ↓の24μs処理遅れを拡大確認

    Args:
        params (TimbaseInput):
            - timebase (str): 'wide' または 'zoom'

    Returns:
        str: JSON {"timebase": "zoom", "s_per_div": 2e-5}
    """
    try:
        tb = await asyncio.to_thread(_osc.set_timebase, params.timebase)
        return json.dumps({"timebase": params.timebase, "s_per_div": tb})
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})


# ════════════════════════════════════════════════════════════
# Tool 4: dho804_collect
# ════════════════════════════════════════════════════════════

class CollectInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wait_seconds: float = Field(
        default=5.0,
        description="統計収集待ち時間 [s]。目安: stat_count / (rpm/60)",
        ge=0.5,
        le=120.0,
    )
    reset_first: bool = Field(
        default=True,
        description="収集前に統計をリセットするか",
    )


@mcp.tool(
    name="dho804_collect",
    annotations={
        "title": "統計収集 (待機)",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def dho804_collect(params: CollectInput, ctx: Context) -> str:
    """統計サンプルを収集するために指定秒数待機する。

    - reset_first=true の場合、まず統計リセットして再収集開始。
    - 待機後 dho804_measure を呼び出して結果を取得する。

    Args:
        params (CollectInput):
            - wait_seconds (float): 待ち時間 [s]
            - reset_first (bool): リセットしてから収集するか

    Returns:
        str: JSON {"status": "ready", "waited_s": 5.0}
    """
    try:
        if params.reset_first:
            await asyncio.to_thread(_osc.reset_stats)
            await ctx.report_progress(0.05, 1.0, "統計リセット完了")

        step = 0.5
        steps = int(params.wait_seconds / step)
        for i in range(steps):
            await asyncio.sleep(step)
            await ctx.report_progress((i + 1) / steps, 1.0, f"収集中 {(i+1)*step:.1f}/{params.wait_seconds:.1f}s")

        return json.dumps({"status": "ready", "waited_s": params.wait_seconds})
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})


# ════════════════════════════════════════════════════════════
# Tool 5: dho804_measure
# ════════════════════════════════════════════════════════════

@mcp.tool(
    name="dho804_measure",
    annotations={
        "title": "測定値取得",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def dho804_measure(ctx: Context) -> str:
    """全測定項目の統計値 (現在値/平均/最大/最小/標準偏差) を取得する。

    dho804_collect の後に呼び出す。
    取得できる測定項目:
      Crank_Period, Crank_Freq, Cam_Period,
      INJ_Width, IGN_Width (NWIDth: LOW=ON期間),
      NZ_to_INJ (処理遅れ), NZ_to_IGN (点火タイミング),
      Cam_to_NZ (カム同期位相), INJ_end_to_IGN (順序確認)

    Returns:
        str: JSON {"measurements": [{"label":..., "unit":..., "avg":..., ...}, ...]}
    """
    await ctx.report_progress(0.2, 1.0, "測定値読み取り中...")
    try:
        rows = await asyncio.to_thread(_osc.read_stats)
        await ctx.report_progress(1.0, 1.0, "完了")
        return json.dumps({
            "measurements": [r.to_dict() for r in rows]
        })
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})


# ════════════════════════════════════════════════════════════
# Tool 6: dho804_evaluate
# ════════════════════════════════════════════════════════════

@mcp.tool(
    name="dho804_evaluate",
    annotations={
        "title": "ECU処理遅れ評価",
        "readOnlyHint": True,
        "destructiveHint": False,
        "idempotentHint": True,
        "openWorldHint": False,
    },
)
async def dho804_evaluate(ctx: Context) -> str:
    """測定値をECUソースコードの理論値と比較して処理遅れを評価する。

    dho804_collect + dho804_measure の後に呼び出すか、単独で呼ぶと最新値で評価する。

    評価項目:
      1. NE_Z↑→INJ↓ 処理遅れ  — 理論最大 24μs (ROUTINE_CYCLE_US)
      2. NE_Z↑→IGN↓ 点火タイミング — MAPの進角から予測した時刻と比較
      3. INJ幅 — calculatedINJ_time × 100μs と比較
      4. IGN幅 — IGNITION_HOLD_US=5000μs と比較
      5. 噴射→点火 順序確認
      6. NZ→INJ ジッタ (stddev)

    Returns:
        str: JSON {
            "rpm": float,
            "crank_period_ms": float,
            "map_entry": {"rpm_range_upper":int, "inj_time_x01ms":int, "ign_ca_deg":int},
            "overall_status": "OK"|"WARN"|"NG"|"NO_DATA",
            "checks": [{"name":str, "status":str, "actual":float, "expected":float,
                        "diff":float, "unit":str, "message":str}, ...],
            "summary": str
        }
    """
    await ctx.report_progress(0.2, 1.0, "測定値読み取り中...")
    try:
        rows = await asyncio.to_thread(_osc.read_stats)
        await ctx.report_progress(0.7, 1.0, "評価計算中...")
        result = evaluate(rows)
        await ctx.report_progress(1.0, 1.0, "評価完了")
        return json.dumps(result.to_dict())
    except Exception as e:
        return json.dumps({"status": "error", "message": str(e)})


# ════════════════════════════════════════════════════════════
# Tool 7: dho804_run_full_measurement
# ════════════════════════════════════════════════════════════

class FullMeasInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    wait_seconds: float = Field(
        default=8.0,
        description="収集待ち時間 [s]",
        ge=1.0,
        le=120.0,
    )
    timebase: str = Field(
        default="wide",
        description="'wide' または 'zoom'",
        pattern=r"^(wide|zoom)$",
    )
    stat_count: int = Field(
        default=300,
        description="統計サンプル数",
        ge=10,
        le=100000,
    )


@mcp.tool(
    name="dho804_run_full_measurement",
    annotations={
        "title": "ECU測定フルシーケンス",
        "readOnlyHint": False,
        "destructiveHint": False,
        "idempotentHint": False,
        "openWorldHint": False,
    },
)
async def dho804_run_full_measurement(params: FullMeasInput, ctx: Context) -> str:
    """セットアップ → 収集 → 測定 → 評価 を一括実行するショートカット。

    接続済み (dho804_connect 呼び出し済み) の状態で使用する。
    個別ツールを組み合わせるのと同じ結果が得られる。

    Args:
        params (FullMeasInput):
            - wait_seconds (float): 収集待ち [s]
            - timebase (str): 'wide' または 'zoom'
            - stat_count (int): 統計サンプル数

    Returns:
        str: JSON {
            "setup": {...},
            "measurements": [...],
            "evaluation": {...}
        }
    """
    # 1. セットアップ
    await ctx.report_progress(0.05, 1.0, "セットアップ中...")
    cfg = await asyncio.to_thread(_osc.setup_ecu, params.timebase, params.stat_count)

    # 2. 統計リセット
    await asyncio.to_thread(_osc.reset_stats)

    # 3. 収集待ち
    step = 0.5
    steps = int(params.wait_seconds / step)
    for i in range(steps):
        await asyncio.sleep(step)
        pct = 0.1 + 0.7 * (i + 1) / steps
        await ctx.report_progress(pct, 1.0, f"収集中 {(i+1)*step:.1f}/{params.wait_seconds:.1f}s")

    # 4. 測定値取得
    await ctx.report_progress(0.82, 1.0, "測定値読み取り中...")
    rows = await asyncio.to_thread(_osc.read_stats)

    # 5. 評価
    await ctx.report_progress(0.92, 1.0, "評価中...")
    result = evaluate(rows)

    await ctx.report_progress(1.0, 1.0, "完了")
    return json.dumps({
        "setup":       cfg,
        "measurements": [r.to_dict() for r in rows],
        "evaluation":  result.to_dict(),
    })


# ════════════════════════════════════════════════════════════
# Resource: ECU設定情報
# ════════════════════════════════════════════════════════════

@mcp.resource("ecu://channel_map")
async def get_channel_map() -> str:
    """DHO804チャンネル割り当て情報を返す"""
    return json.dumps(CHANNEL_MAP, ensure_ascii=False, indent=2)


@mcp.resource("ecu://default_map")
async def get_default_map() -> str:
    """ECUデフォルトMAPテーブルを返す"""
    return json.dumps(
        [{"rpm": e.rpm, "inj_time_x01ms": e.inj_time, "ign_ca_deg": e.ign_ca}
         for e in DEFAULT_MAP],
        ensure_ascii=False, indent=2,
    )


@mcp.resource("ecu://thresholds")
async def get_thresholds() -> str:
    """評価しきい値を返す"""
    return json.dumps({
        "NZ_INJ_delay_ok_us":    Thresholds.NZ_INJ_DELAY_OK_US,
        "NZ_INJ_delay_warn_us":  Thresholds.NZ_INJ_DELAY_WARN_US,
        "IGN_timing_ok_us":      Thresholds.IGN_TIMING_OK_US,
        "IGN_timing_warn_us":    Thresholds.IGN_TIMING_WARN_US,
        "INJ_width_ok_us":       Thresholds.INJ_WIDTH_OK_US,
        "IGN_width_ok_us":       Thresholds.IGN_WIDTH_OK_US,
    }, indent=2)


# ════════════════════════════════════════════════════════════

if __name__ == "__main__":
    mcp.run()
