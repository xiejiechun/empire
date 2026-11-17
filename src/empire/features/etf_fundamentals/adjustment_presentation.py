"""ETF task preview fields; list projections exclude lengthy evidence."""


def content(view):
    fields = {
        "events": "event_key:事件身份|effective_date:实施日:date|record_date:登记日:date|event_type:事件类型|status:实施状态|ratio_new:新份额比例:decimal|ratio_old:旧份额比例:decimal|pre_shares:折算前实际总份额:decimal:份|post_shares:折算后实际总份额:decimal:份|rounding_rule:舍入规则|snapshot_basis:快照边界|sequence:当日顺序:integer|notice_id:公告编号|announced_date:公告日:date|evidence_url:来源链接",
        "basis": "valid_from:保守适用起日:date|valid_to:适用止日:date|currency:计价币种|nav_basis_shares:净值基数:decimal:份|notice_id:公告编号|announced_date:公告日:date|evidence_url:来源链接",
        "coverage": "event_year:年度:integer|verified_from:核验起日:date|verified_through:核验止日:date|row_count:事件数:integer|index_count:已读公告数:integer|unresolved_count:未解释公告数:integer|contract_version:契约版本:integer|version_observed_at:正文版本时间:date",
    }[view.fixed["kind"]]
    if view.hidden and view.fixed["kind"] != "coverage":
        fields += "|evidence_excerpt:必要证据摘录:longtext|document_hash:文件摘要|version_observed_at:正文版本时间:date"
    return (
        "events",
        view.title,
        "实施结果与发现清单分开核验；未确认、计价依据或覆盖缺失时不参与净申赎金额。比例按新/旧转换，现金分红不调整总份额；只读已有归档。",
        "unified_code:证券代码|" + fields,
    )
