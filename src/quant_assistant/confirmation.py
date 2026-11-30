"""Industry breadth and disclosed fundamental evidence for low-position recoveries."""

from collections import defaultdict
from itertools import chain
from statistics import median

from .evaluation import _valid_quote
from .signals import rank_candidates


LABELS = {
    "improved": "原连续回升", "covered": "原规则 · 双因子可测",
    "industry_only": "仅加行业确认", "fundamental_only": "仅加基本面确认",
    "confirmed": "行业与基本面双确认", "pool": "同期股票池",
}


def financial_fields(info):
    available = max(filter(None, (info.published, info.updated)), default=None)
    return {
        "financial_pass": info.improving, "financial_status": info.status, "source": info.source,
        "filing_url": info.url, "report_period": str(info.period) if info.period else None,
        "published": str(info.published) if info.published else None,
        "available_date": str(available) if available else None,
        "revenue_yoy": info.revenue_yoy, "profit_yoy": info.profit_yoy, "net_profit": info.parent_profit,
    }


def factor_rows(history_sessions, day, company_store, codes):
    """Use the last 21 common sessions. Each candidate is excluded from both medians."""
    codes = list(codes)
    window = history_sessions[-21:]
    if not window or not codes:
        return {}
    if any(bar.date > day for session in window for bar in session.values()):
        raise ValueError("同行涨幅窗口包含信号日以后的行情")
    returns, sectors = {}, defaultdict(dict)
    if len(window) == 21:
        for code in window[-1]:
            if all(_valid_quote(s.get(code)) for s in window):
                returns[code] = window[-1][code].close / window[0][code].close - 1
    evidence = {code: company_store.asof(day, code) for code in set(returns) | set(codes)}
    for code, value in returns.items():
        sector = evidence[code].industry
        if sector:
            sectors[sector][code] = value
    result = {}
    for code in codes:
        info = evidence[code]
        peers = [value for other, value in sectors[info.industry].items() if other != code]
        market = [value for other, value in returns.items() if other != code]
        excess = median(peers) - median(market) if len(peers) >= 3 else None
        result[code] = {
            "industry": info.industry, "industry_date": str(info.industry_date) if info.industry_date else None,
            "peer_count": len(peers), "industry_excess": excess, "industry_pass": None if excess is None else excess > 0,
            **financial_fields(info),
        }
    return result


def price_ranks(window, day):
    return rank_candidates(chain.from_iterable(s.values() for s in window), day,
                           max(1, len(window[-1])), strategy="improved")


def selections(window, day, store, limit, *, ranked=None):
    """Select before reading any forward labels. Apply extra gates before truncation."""
    if ranked is None:
        ranked = price_ranks(window, day)
    codes = [c.symbol for c in ranked]
    factors = factor_rows(window, day, store, codes)
    industry = [c for c in codes if factors[c]["industry_pass"] is True]
    financial = [c for c in codes if factors[c]["financial_pass"] is True]
    covered = [c for c in codes if all(factors[c][key] is not None for key in ("industry_pass", "financial_pass"))]
    both = [c for c in industry if factors[c]["financial_pass"] is True]
    return {"improved": codes[:limit], "covered": covered[:limit], "industry_only": industry[:limit],
            "fundamental_only": financial[:limit], "confirmed": both[:limit]}, factors, ranked
