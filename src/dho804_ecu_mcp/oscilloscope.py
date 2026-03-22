"""
DHO804 SCPI制御ラッパー
Programming Guide (DHO800/DHO900) に基づく実装
"""
from __future__ import annotations
import asyncio
import time
from dataclasses import dataclass, field
from typing import Optional
import pyvisa

# ── オシロ設定定数 ────────────────────────────────────────
# UNO R4 RA4M1: 0〜3.3V CMOS出力
CH_SCALE_V:   float = 1.0    # [V/div]
CH_OFFSET_V:  float = 1.65   # [V] 信号中心
TRIG_LEVEL_V: float = 1.65   # [V]

# タイムベース
TIMEBASE_WIDE_S: float = 5e-3   # 全体確認 (5ms/div)
TIMEBASE_ZOOM_S: float = 20e-6  # 処理遅れ拡大 (20μs/div)

# 測定項目定義
# (label, SCPI item引数, 単位, 説明)
MEASUREMENT_DEFS: list[tuple[str, str, str, str]] = [
    ("Crank_Period",   "PERiod,CHANnel1",             "s",   "クランク周期 NE_Z 1pulse/rev"),
    ("Crank_Freq",     "FREQuency,CHANnel1",           "Hz",  "クランク周波数"),
    ("Cam_Period",     "PERiod,CHANnel2",              "s",   "カム周期 2rev/pulse"),
    # INJ/IGN は LOW=ON → NWIDth(負パルス幅) で測定
    ("INJ_Width",      "NWIDth,CHANnel3",              "s",   "燃料噴射パルス幅 LOW=ON期間"),
    ("IGN_Width",      "NWIDth,CHANnel4",              "s",   "点火ドウェル幅 LOW=ON期間"),
    # 処理遅れ: NE_Z↑(Rising)→INJ↓(Falling) = RFDelay
    ("NZ_to_INJ",      "RFDelay,CHANnel1,CHANnel3",   "s",   "NE_Z↑→INJ↓ 処理遅れ"),
    # 点火タイミング: NE_Z↑→IGN↓ = RFDelay
    ("NZ_to_IGN",      "RFDelay,CHANnel1,CHANnel4",   "s",   "NE_Z↑→IGN↓ 点火タイミング"),
    # カム同期: G_IN↓(Falling)→NE_Z↑(Rising) = FRDelay
    ("Cam_to_NZ",      "FRDelay,CHANnel2,CHANnel1",   "s",   "G_IN↓→NE_Z↑ カム→クランク0°位相"),
    # 噴射終了→点火開始: INJ↑(Rising)→IGN↓(Falling) = RFDelay
    ("INJ_end_to_IGN", "RFDelay,CHANnel3,CHANnel4",   "s",   "INJ↑(噴射終了)→IGN↓(点火開始)"),
]


@dataclass
class StatRow:
    label:    str
    unit:     str
    desc:     str
    current:  Optional[float]
    avg:      Optional[float]
    maximum:  Optional[float]
    minimum:  Optional[float]
    stddev:   Optional[float]

    def to_dict(self) -> dict:
        return {
            "label":   self.label,
            "unit":    self.unit,
            "desc":    self.desc,
            "current": self.current,
            "avg":     self.avg,
            "max":     self.maximum,
            "min":     self.minimum,
            "stddev":  self.stddev,
        }


class DHO804:
    """DHO804 SCPIラッパー (同期版 / asyncio.to_thread で使用)"""

    def __init__(self) -> None:
        self._rm:  Optional[pyvisa.ResourceManager] = None
        self._osc: Optional[pyvisa.Resource] = None
        self._address: str = ""

    # ── 接続 ──────────────────────────────────────────────

    def connect(self, address: str, timeout_ms: int = 15000) -> str:
        """VISA接続。返値: IDN文字列"""
        self._rm  = pyvisa.ResourceManager()
        self._osc = self._rm.open_resource(address)
        self._osc.timeout = timeout_ms
        self._osc.write_termination = '\n'
        self._osc.read_termination  = '\n'
        self._address = address
        idn = self._osc.query("*IDN?").strip()
        return idn

    def disconnect(self) -> None:
        if self._osc:
            try:
                self._osc.close()
            except Exception:
                pass
        self._osc = None

    @property
    def connected(self) -> bool:
        return self._osc is not None

    def _check(self) -> None:
        if not self._osc:
            raise RuntimeError("オシロスコープに接続されていません。dho804_connect を先に実行してください。")

    # ── 書き込み / クエリ ──────────────────────────────────

    def write(self, cmd: str) -> None:
        self._check()
        self._osc.write(cmd)  # type: ignore

    def query(self, cmd: str) -> str:
        self._check()
        return self._osc.query(cmd).strip()  # type: ignore

    def query_float(self, cmd: str) -> Optional[float]:
        try:
            return float(self.query(cmd))
        except (ValueError, pyvisa.errors.VisaIOError):
            return None

    # ── セットアップ ──────────────────────────────────────

    def setup_ecu(self, timebase: str = "wide", stat_count: int = 300) -> dict:
        """ECU測定用にオシロを初期化する。
        timebase: 'wide' (5ms/div) または 'zoom' (20μs/div)
        """
        self._check()
        tb = TIMEBASE_WIDE_S if timebase == "wide" else TIMEBASE_ZOOM_S

        self.write(":RUN")
        time.sleep(0.2)

        self.write(f":TIMebase:MAIN:SCALe {tb}")
        self.write(":TIMebase:MAIN:OFFSet 0")

        for ch in range(1, 5):
            self.write(f":CHANnel{ch}:DISPlay ON")
            self.write(f":CHANnel{ch}:SCALe {CH_SCALE_V}")
            self.write(f":CHANnel{ch}:OFFSet {-CH_OFFSET_V}")
            self.write(f":CHANnel{ch}:COUPling DC")
            self.write(f":CHANnel{ch}:BWLimit OFF")

        # トリガ: CH1(NE_Z_IN) 立ち上がりエッジ
        self.write(":TRIGger:MODE EDGE")
        self.write(":TRIGger:EDGE:SOURce CHANnel1")
        self.write(":TRIGger:EDGE:SLOPe POSitive")
        self.write(f":TRIGger:EDGE:LEVel {TRIG_LEVEL_V}")

        # 統計設定
        self.write(":MEASure:CLEar")
        time.sleep(0.1)
        self.write(f":MEASure:STATistic:COUNt {stat_count}")
        self.write(":MEASure:STATistic:DISPlay ON")

        for _, item_arg, *_ in MEASUREMENT_DEFS:
            self.write(f":MEASure:STATistic:ITEM {item_arg}")
            time.sleep(0.04)

        return {
            "timebase": timebase,
            "timebase_s_per_div": tb,
            "stat_count": stat_count,
            "channels_configured": 4,
            "trigger": "CH1(NE_Z_IN) RISING EDGE @ 1.65V",
            "measurements_registered": len(MEASUREMENT_DEFS),
        }

    def set_timebase(self, timebase: str) -> float:
        """タイムベース切り替え。返値: s/div"""
        tb = TIMEBASE_WIDE_S if timebase == "wide" else TIMEBASE_ZOOM_S
        self.write(f":TIMebase:MAIN:SCALe {tb}")
        return tb

    def reset_stats(self) -> None:
        """統計データをリセットして再収集開始"""
        self.write(":MEASure:STATistic:RESet")

    # ── 測定値取得 ────────────────────────────────────────

    def read_stats(self) -> list[StatRow]:
        """全測定項目の統計値を取得"""
        rows: list[StatRow] = []
        for label, item_arg, unit, desc in MEASUREMENT_DEFS:
            vals: dict[str, Optional[float]] = {}
            for st in ("CURRent", "MAXimum", "MINimum", "AVERages", "DEViation"):
                vals[st] = self.query_float(
                    f":MEASure:STATistic:ITEM? {st},{item_arg}"
                )
            rows.append(StatRow(
                label=label, unit=unit, desc=desc,
                current=vals["CURRent"],
                avg=vals["AVERages"],
                maximum=vals["MAXimum"],
                minimum=vals["MINimum"],
                stddev=vals["DEViation"],
            ))
        return rows

    def read_single(self, item_arg: str) -> Optional[float]:
        """単一測定値の現在値を返す"""
        return self.query_float(f":MEASure:ITEM? {item_arg}")

    def get_run_state(self) -> str:
        """RUN状態を返す: RUN / STOP / T'D"""
        return self.query(":TRIGger:STATus?")
