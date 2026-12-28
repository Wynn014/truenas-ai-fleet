"""Study flashcards & 24/7 quick notes helpers for the Discord AI Fleet."""
from __future__ import annotations

import json
import random
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

TZ = ZoneInfo("Asia/Manila")
DATA_DIR = Path("/app/data")
STUDY_PATH = DATA_DIR / "study_progress.json"
NOTES_DIR = DATA_DIR / "notes"
NOTES_FILE = NOTES_DIR / "quick-notes.md"

DECKS: dict[str, list[dict[str, str]]] = {
    "japanese": [
        {"id": "jp-1", "q": "食べる (たべる)", "a": "to eat (Ichidan / Ru-verb) · て-form: 食べて · past: 食べた"},
        {"id": "jp-2", "q": "読む (よむ)", "a": "to read (Godan / U-verb) · て-form: 読んで · potential: 読める"},
        {"id": "jp-3", "q": "聞く (きく)", "a": "to listen / to ask (Godan) · て-form: 聞いて · past: 聞いた"},
        {"id": "jp-4", "q": "新しい (あたらしい)", "a": "new (い-adjective) · negative: 新しくない · past: 新しかった"},
        {"id": "jp-5", "q": "静か (しずか)", "a": "quiet (な-adjective) · modifier: 静かな部屋 (quiet room)"},
        {"id": "jp-6", "q": "〜なければならない (N4)", "a": "must / have to do ~ · Example: 勉強しなければならない (must study)"},
        {"id": "jp-7", "q": "〜ことができる (N4)", "a": "can / be able to ~ · Example: 日本語を話すことができる"},
        {"id": "jp-8", "q": "〜てみる (N4)", "a": "try doing ~ · Example: 食べてみてください (please try eating it)"},
        {"id": "jp-9", "q": "届く (とどく) vs 届ける (とどける)", "a": "intransitive (arrives/reaches) vs transitive (deliver something)"},
        {"id": "jp-10", "q": "準備 (じゅんび)", "a": "preparation (Noun / する-verb) · 準備する = to prepare"},
        {"id": "jp-11", "q": "経験 (けいけん)", "a": "experience (Noun / する-verb) · いい経験 = good experience"},
        {"id": "jp-12", "q": "約束 (やくそく)", "a": "promise / appointment · 約束を守る = keep a promise"},
    ],
    "mandarin": [
        {"id": "zh-1", "q": "谢谢 (xièxie)", "a": "Thank you · Reply: 不客气 (bú kèqi) = You're welcome"},
        {"id": "zh-2", "q": "学习 (xuéxí)", "a": "to study / learn · 我在学习中文 (I am studying Chinese)"},
        {"id": "zh-3", "q": "工作 (gōngzuò)", "a": "work / job · 你做什么工作？(What work do you do?)"},
        {"id": "zh-4", "q": "时间 (shíjiān)", "a": "time · 我没有时间 (I don't have time)"},
        {"id": "zh-5", "q": "准备 (zhǔnbèi)", "a": "to prepare / plan to · 我准备去学习 (I'm getting ready to study)"},
        {"id": "zh-6", "q": "帮助 (bāngzhù)", "a": "help / to help · 谢谢你的帮助 (Thanks for your help)"},
        {"id": "zh-7", "q": "电脑 (diànnǎo)", "a": "computer · 我的电脑 (my computer)"},
        {"id": "zh-8", "q": "问题 (wèntí)", "a": "question / problem · 没问题 (méi wèntí = no problem)"},
    ],
    "python": [
        {"id": "py-1", "q": "List comprehension vs Generator expression", "a": "[x*2 for x in nums] builds the whole list in RAM; (x*2 for x in nums) yields lazily one item at a time."},
        {"id": "py-2", "q": "dict.get(key, default) vs dict[key]", "a": "d.get(k, default) returns default safely if missing; d[k] raises KeyError."},
        {"id": "py-3", "q": "What does if __name__ == '__main__': do?", "a": "Runs the block only when executed directly (python script.py), not when imported as a module."},
        {"id": "py-4", "q": "asyncio.gather(*tasks)", "a": "Runs multiple coroutines concurrently on the event loop and returns their results in order."},
        {"id": "py-5", "q": "Mutable default argument trap: def f(x=[]):", "a": "The list is created once at function definition and shared across calls! Use x=None then x = x or []."},
        {"id": "py-6", "q": "with open(path) as f: (Context Manager)", "a": "Guarantees the file handle is closed automatically when the block exits, even if an exception occurs."},
    ],
    "networking": [
        {"id": "net-1", "q": "How many usable hosts in a /24 vs /26 subnet?", "a": "/24 = 254 usable hosts (256 - 2). /26 = 62 usable hosts (64 - 2)."},
        {"id": "net-2", "q": "OSI Layer 2 vs Layer 3", "a": "Layer 2 (Data Link): MAC addresses, switches, VLANs, ARP. Layer 3 (Network): IP addresses, routers, ICMP, OSPF/BGP."},
        {"id": "net-3", "q": "TCP 3-Way Handshake", "a": "SYN (client -> server) -> SYN-ACK (server -> client) -> ACK (client -> server)."},
        {"id": "net-4", "q": "What does DNS A vs AAAA vs CNAME record do?", "a": "A = IPv4 address, AAAA = IPv6 address, CNAME = alias pointing to another domain name."},
        {"id": "net-5", "q": "VLAN Trunking (802.1Q)", "a": "Carries multiple VLANs over a single switch-to-switch link by inserting a 4-byte VLAN tag into Ethernet frames."},
        {"id": "net-6", "q": "WireGuard / Tailscale NAT Traversal", "a": "Uses UDP hole-punching (STUN/ICE) for direct peer-to-peer encrypted tunnels, falling back to DERP relays if double-NAT blocks direct UDP."},
    ],
    "cloud": [
        {"id": "cld-1", "q": "Reverse Proxy (Caddy / Nginx)", "a": "Sits in front of backend services, routes requests by hostname (e.g. grafana.home), and terminates TLS/HTTPS."},
        {"id": "cld-2", "q": "Prometheus Pull Model + Blackbox Exporter", "a": "Prometheus scrapes /metrics on a schedule; Blackbox Exporter probes HTTP/DNS/ICMP endpoints and exposes probe_success."},
        {"id": "cld-3", "q": "Docker Bind Mount vs Named Volume", "a": "Bind mount maps a specific host path (/mnt/YOUR_POOL/...); Named volume is managed by Docker under its data root."},
        {"id": "cld-4", "q": "AWS Shared Responsibility Model", "a": "AWS secures the cloud (hardware, hypervisor, global infra); Customer secures IN the cloud (OS patches, IAM, data, security groups)."},
        {"id": "cld-5", "q": "Ansible Idempotency", "a": "Running the same playbook multiple times produces the same desired state without breaking or duplicating already-configured resources."},
    ],
}


def _load_study() -> dict[str, Any]:
    try:
        return json.loads(STUDY_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {"reviewed": 0, "easy": 0, "hard_ids": [], "last_date": "", "streak": 0}


def _save_study(state: dict[str, Any]) -> None:
    STUDY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STUDY_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
    tmp.replace(STUDY_PATH)


def pick_card(subject: str = "japanese") -> tuple[str, dict[str, str], dict[str, Any]]:
    subj = subject.lower()
    if subj == "random" or subj not in DECKS:
        subj = random.choice(list(DECKS.keys()))
    deck = DECKS[subj]
    state = _load_study()
    hard_ids = set(state.get("hard_ids", []))
    hard_cards = [c for c in deck if c["id"] in hard_ids]
    if hard_cards and random.random() < 0.65:
        card = random.choice(hard_cards)
    else:
        card = random.choice(deck)
    return subj, card, state


def record_review(card_id: str, easy: bool) -> dict[str, Any]:
    state = _load_study()
    today = datetime.now(TZ).strftime("%Y-%m-%d")
    last = state.get("last_date", "")
    if last != today:
        state["streak"] = int(state.get("streak", 0)) + 1
        state["last_date"] = today
    state["reviewed"] = int(state.get("reviewed", 0)) + 1
    hard_ids: list[str] = list(state.get("hard_ids", []))
    if easy:
        state["easy"] = int(state.get("easy", 0)) + 1
        if card_id in hard_ids:
            hard_ids.remove(card_id)
    else:
        if card_id not in hard_ids:
            hard_ids.append(card_id)
    state["hard_ids"] = hard_ids
    _save_study(state)
    return state


def study_summary() -> dict[str, Any]:
    state = _load_study()
    total_cards = sum(len(v) for v in DECKS.values())
    return {
        "total_cards": total_cards,
        "reviewed": int(state.get("reviewed", 0)),
        "easy": int(state.get("easy", 0)),
        "hard_due": len(state.get("hard_ids", [])),
        "streak": int(state.get("streak", 0)),
        "last_date": state.get("last_date") or "none yet",
    }


def add_note(text: str, tag: str = "general") -> str:
    NOTES_DIR.mkdir(parents=True, exist_ok=True)
    ts = datetime.now(TZ).strftime("%Y-%m-%d %I:%M %p PHT")
    clean_tag = (tag or "general").strip().lstrip("#").lower() or "general"
    entry = f"- [{ts}] (#{clean_tag}) {text.strip()}\n"
    with NOTES_FILE.open("a", encoding="utf-8") as f:
        f.write(entry)
    return entry.strip()


def list_notes(limit: int = 10) -> list[str]:
    if not NOTES_FILE.exists():
        return []
    lines = [ln.strip() for ln in NOTES_FILE.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    return lines[-limit:][::-1]


def search_notes(query: str, limit: int = 10) -> list[str]:
    q = query.strip().lower()
    if not q or not NOTES_FILE.exists():
        return []
    lines = [ln.strip() for ln in NOTES_FILE.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    matches = [ln for ln in lines if q in ln.lower()]
    return matches[-limit:][::-1]


def notes_count() -> int:
    if not NOTES_FILE.exists():
        return 0
    return sum(1 for ln in NOTES_FILE.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip())

