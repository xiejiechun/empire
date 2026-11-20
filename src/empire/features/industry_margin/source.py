"""Exact page protocol: latest date and one complete date without pagination."""

import json
import re

from empire.features.industry_margin.contract import day, number, validate

PAGE = "http://page2.tdx.com.cn:7615/site/tdxsj/html/tdxsj_rzrq_rzrqhy.html"
URL = "http://page2.tdx.com.cn:7615/TQLEX?Entry=CWServ.tdxsj_rzrq_hy"
COLUMNS = ["rqye", "T003", "T004", "T005", "T007", "T008", "T006", "hy"]


def params(stamp):
    return ["1", day(stamp).replace("-", "")] if stamp is not None else ["0", ""]


def transient_query_timeout(response):
    """This Entry's observed cache timeout shares the HTTP attempt budget."""
    if len(response.content) > 4096:
        return False
    try:
        body = json.loads(response.content)
    except (ValueError, UnicodeError):
        return False
    return (isinstance(body, dict) and type(body.get('ErrorCode')) is int
            and body['ErrorCode'] == -1009 and body.get('ErrorInfo') == 'cache语句执行超时'
            and body.get('ResultSets') in (None, []))


def parse(body, *, latest=False, through=None):
    if not isinstance(body, dict) or type(body.get("ErrorCode")) is not int or body["ErrorCode"]:
        code = body.get('ErrorCode') if isinstance(body, dict) else '未知'
        reason = ('（来源cache语句执行超时）' if type(code) is int and code == -1009
                  and body.get('ErrorInfo') == 'cache语句执行超时' else '')
        raise ValueError(f'行业融资融券来源错误：{code}{reason}，不能解释为空记录')
    sets = body.get("ResultSets")
    if not isinstance(sets, list) or len(sets) != 1 or not isinstance(sets[0], dict):
        raise ValueError("行业融资融券结果集契约改变")
    result = sets[0]
    rows = result.get("Content")
    if (
        result.get("ColName") != (["mxt"] if latest else COLUMNS)
        or not isinstance(rows, list)
        or type(result.get("Count")) is not int
        or result["Count"] != len(rows)
        or any(not isinstance(r, list) or len(r) != (1 if latest else 8) for r in rows)
    ):
        raise ValueError("行业融资融券列、集合或来源条数不符")
    if latest:
        if (
            len(rows) != 1
            or not isinstance(rows[0][0], str)
            or not re.fullmatch(r"\d{8}", rows[0][0])
        ):
            raise ValueError("行业融资融券最新日期无效")
        s = rows[0][0]
        stamp = day(s[:4] + "-" + s[4:6] + "-" + s[6:])
        if through is not None and stamp > through:
            raise ValueError("行业融资融券来源日期超前")
        return stamp
    return validate(
        sorted([[r[-1], *[number(v) for v in r[:-1]]] for r in rows], key=lambda r: r[0])
    )
