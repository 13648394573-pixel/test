#!/usr/bin/env python3
"""Parse raw evidence captures into structured .meta.json sidecars.

Supported evidence types (auto-detected by content):
  - Huawei MA5800-X7 OLT CLI logs  -> F/S/P, ONT-ID, run state, O5, optical
  - ONU web page text captures     -> PON status (O5/optical power), ping stats

The original evidence files are never modified; each parsed file gets a
sibling `<name>.meta.json`.

Usage:
    python tools/parse_evidence.py <evidence_file_or_dir> [...]
"""
from __future__ import annotations

import json
import re
import sys
from hashlib import sha256
from pathlib import Path


def _match(match: "re.Match[str] | None") -> str | None:
    return _clean(match.group(1)) if match else None


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


def parse_olt_cli(text: str) -> dict:
    data: dict = {"type": "olt_cli", "onts": []}
    blocks = re.split(r"(?=display ont info)", text)
    for block in blocks:
        if "ONT-ID" not in block:
            continue
        entry = {
            "fsp": _match(re.search(r"F/S/P\s*:\s*(\S+)", block)),
            "ont_id": _match(re.search(r"ONT-ID\s*:\s*(\S+)", block)),
            "run_state": _match(re.search(r"Run state\s*:\s*(\S+)", block)),
            "config_state": _match(re.search(r"Config state\s*:\s*(\S+)", block)),
            "match_state": _match(re.search(r"Match state\s*:\s*(\S+)", block)),
            "sn": _match(re.search(r"SN\s*:\s*(\S+)", block)),
            "authentic_type": _match(re.search(r"Authentic type\s*:\s*(\S+)", block)),
            "last_down_cause": _match(re.search(r"Last down cause\s*:\s*(\S+)", block)),
            "last_up_time": _match(re.search(r"Last up time\s*:\s*(.+)", block)),
        }
        data["onts"].append(entry)
    return data


def parse_ping_diag(text: str) -> dict:
    data: dict = {"type": "ping_diag"}
    stats = re.search(
        r"(\d+) packets transmitted,\s*(\d+) packets received,\s*(\d+)% packet loss",
        text,
    )
    if stats:
        data.update(
            {
                "packets_transmitted": int(stats.group(1)),
                "packets_received": int(stats.group(2)),
                "packet_loss_percent": int(stats.group(3)),
            }
        )
    rtt = re.search(
        r"round-trip min/avg/max\s*=\s*([\d.]+)/([\d.]+)/([\d.]+)\s*ms",
        text,
    )
    if rtt:
        data.update(
            {
                "rtt_min_ms": float(rtt.group(1)),
                "rtt_avg_ms": float(rtt.group(2)),
                "rtt_max_ms": float(rtt.group(3)),
            }
        )
    return data


def parse_pon_status(text: str) -> dict:
    data: dict = {"type": "pon_status"}
    mapping = {
        "temperature_c": r"Temperature\s+([\d.-]+)\s*C",
        "voltage_v": r"Voltage\s+([\d.-]+)\s*V",
        "tx_power_dbm": r"Tx Power\s+([\d.-]+)\s*dBm",
        "rx_power_dbm": r"Rx Power\s+([\d.-]+)\s*dBm",
        "bias_current_ma": r"Bias Current\s+([\d.-]+)\s*mA",
    }
    for key, pattern in mapping.items():
        match = re.search(pattern, text)
        if match:
            data[key] = float(match.group(1))
    state = re.search(r"ONU State\s+(\S+)", text)
    if state:
        data["onu_state"] = state.group(1)
    onu_id = re.search(r"ONU ID\s+(\S+)", text)
    if onu_id:
        data["onu_id"] = onu_id.group(1)
    loid = re.search(r"LOID Status\s+([\w ]+\S)", text)
    if loid:
        data["loid_status"] = loid.group(1)
    return data


def parse_text(text: str) -> dict:
    if "display ont info" in text:
        return parse_olt_cli(text)
    if "packets transmitted" in text and "packet loss" in text:
        return parse_ping_diag(text)
    if "Rx Power" in text or "ONU State" in text:
        return parse_pon_status(text)
    return {"type": "unknown"}


def judge(parsed: dict) -> dict:
    """Auto-judgement rules shared by all parsers."""
    checks: dict[str, object] = {}
    if parsed.get("type") == "olt_cli" and parsed.get("onts"):
        checks["ont_online"] = all(
            ont.get("run_state") == "online" for ont in parsed["onts"]
        )
    if parsed.get("type") == "pon_status":
        if "onu_state" in parsed:
            checks["onu_o5"] = parsed["onu_state"] == "O5"
        if "rx_power_dbm" in parsed:
            # Typical GPON Class B+ receiver sensitivity threshold.
            checks["rx_power_above_-27dBm"] = parsed["rx_power_dbm"] > -27.0
    if parsed.get("type") == "ping_diag":
        if "packet_loss_percent" in parsed:
            checks["no_packet_loss"] = parsed["packet_loss_percent"] == 0
        if "rtt_avg_ms" in parsed:
            checks["avg_rtt_below_100ms"] = parsed["rtt_avg_ms"] < 100.0
    return checks


def process_file(path: Path) -> Path | None:
    raw = path.read_text(encoding="utf-8", errors="replace")
    parsed = parse_text(raw)
    if parsed.get("type") == "unknown":
        return None
    meta = {
        "source_file": path.name,
        "source_sha256": sha256(path.read_bytes()).hexdigest(),
        "parser_version": 1,
        "parsed": parsed,
        "checks": judge(parsed),
    }
    out = path.with_name(path.name + ".meta.json")
    out.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return out


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 1
    generated = 0
    for arg in sys.argv[1:]:
        target = Path(arg)
        candidates = (
            sorted(target.rglob("*"))
            if target.is_dir()
            else [target]
        )
        for path in candidates:
            if not path.is_file() or path.suffix not in {".txt", ".log"}:
                continue
            out = process_file(path)
            if out:
                print(f"parsed {path} -> {out.name}")
                generated += 1
    print(f"done, {generated} meta file(s) generated")
    return 0


if __name__ == "__main__":
    sys.exit(main())
