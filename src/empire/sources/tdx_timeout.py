"""Observed TDX query timeout response."""
import json


def transient_query_timeout(response):
    """Recognize the short TDX cache timeout envelope without business results."""
    if len(response.content) > 4096:
        return False
    try:
        body = json.loads(response.content)
    except (ValueError, UnicodeError):
        return False
    return is_query_timeout(body)


def is_query_timeout(body):
    return (isinstance(body, dict) and type(body.get('ErrorCode')) is int
            and body['ErrorCode'] == -1009 and body.get('ErrorInfo') == 'cache语句执行超时'
            and body.get('ResultSets') in (None, []))
