"""Rejected free-text recognizer, retained only to reproduce the transfer experiment.

One known false positive is a strict inequality treated as equality. No runtime
module imports this code. See docs/VISIBLE_LOG_CONFLICT.md.
"""

import re
import unicodedata

# Broader checks never generate edits or compute offsets in normalized text.
_ALIASES = {
    "日誌": "日志",
    "紀錄": "记录",
    "記錄": "记录",
    "錯誤": "错误",
    "報錯": "报错",
    "狀態碼": "状态码",
    "回應": "响应",
    "請求": "请求",
    "筆": "笔",
    "條": "条",
    "個": "个",
    "級別": "级别",
    "發現": "发现",
    "出現": "出现",
    "觀察": "观察",
    "沒有": "没有",
    "沒": "没",
    "無": "无",
    "見": "见",
    "過": "过",
    "數": "数",
    "為": "为",
    "傳回": "返回",
    "回傳": "返回",
    "訪問": "访问",
    "這": "这",
    "頁": "页",
    "後": "后",
    "僅": "仅",
    "異常": "异常",
    "時間": "时间",
    "分鐘": "分钟",
    "範圍": "范围",
    "連續": "连续",
    "不確定": "不确定",
    "並": "并",
    "應該": "应该",
    "問題": "问题",
}
_LIMIT = re.compile(
    r"""[“”‘’「」『』"'?<>\x60/\[\]\n\r]|"""
    r"假如|假设|如果|倘若|只要|若|是否|有无|有没有|据说|推测|听说|声称|猜想|假定|引用|模板|"
    r"必须|应当|应该|需要|例如|举例|可能|尚未|有待|待核|不确定|无法|未确认|没确认|没查|"
    r"才可|才能|方可|前提|条件|目标|要求|只有确认|建议|结案|通过后|排查项|假说|能否|不敢|不排除|"
    r"上[一个]?班|交接|说法|提到|声称|所说|转述|原文|撤回|有误|不准确|未经|没核|未经核对|"
    r"调用|依赖|请求到|客户端|健康|下单|支付|购物车|订单|推荐|商品|特定|成功的请求|部分|样本|"
    r"至少|至多|仅在|只在|每分钟|只统计|几乎|平均|单独|其它服务|排除了|之外|另一个|前一|"
    r"不能|并非|不是|并不|并无证据|否认|不成立|不对|不符|推翻|不可信|无依据|没有证据|不代表|"
    r"之前|之后|此前|以后|事后|先前|刚才|昨天|上轮|上次|过去|历史|期间|最近|近\d|小时|分钟|秒|"
    r"凌晨|当时|现在|当前|回滚|上线|恢复|重启后|持续|连续|间歇|偶发|频繁|大量|明显|[0-9]:[0-9]|"
    r"除了|排除掉|除去|去掉|剔除|过滤|筛选|剩下|其他请求|其它请求|其余|(?<!级)别的|另外|其他错误|更多|"
    r"下游|上游|代理|容器|sidecar|ingress|网关|其他服务|数据库|健康检查|探针|后端|连接|"
    r"payment|checkout|catalog|cart|(?:^|[^a-z])(?:get|post|put|delete|patch|head)(?![a-z])"
)
_MISS = (
    r"(?:没(?:有)?|未|从未|从没(?:有)?|找不到|看不到|查不到|不存在|不曾|无)"
    r"(?:(?:发现|看到|见到?|看见|查到|找到|报出|出现|产生|发生|记录到?|观察到|打印|写入|检索到|"
    r"捕获到?|打出|返回|收到|给出|响应|包含|显示)(?:过|了)?)?"
    r"(?:任何(?:一类落在)?|一[条笔次个]|哪[条笔次个]以)?"
)
_ZERO = (
    r"(?:(?:数(?:量)?|次数|总数|计数)?(?:一共|共|合计|总计)?(?:为|等于|是|:|=|出现了?)"
    r"(?:0|零)(?:次|条|笔|个)?|(?:数(?:量)?|次数|总数|计数|一共|共|合计|总计)(?:0|零)(?:次|条|笔|个)?)"
)
_ERR = r"(?:requesterror|error|报过?错|错误)(?:级别?|日志|消息|信息|记录|条目|(?:级别?)?的?(?:记录|条目|消息|日志))?"
_CODE = r"(?:(?:http)?(?:返回码|响应码|状态码)?(?:为|是|:|=)?)(?:500|五百|5xx)"
_STATUS = _CODE + r"(?:这个状态码结束|(?:的)?(?:响应|请求|记录|日志|错误|报错|状态码))?"
_END = r"(?=$|[。;,!、])"


def _absence(noun: str):
    return re.compile(
        rf"(?:{_MISS}{noun}|{noun}(?:{_ZERO}|(?:一[次条笔个])?(?:都|也)?"
        r"(?:没(?:有)?(?:出现|发现|返回|找到|看到)?过?|未见|不存在|找不出来|找不到)))" + _END
    )


_STATUS_ABSENT = _absence(_STATUS)
_ERROR_ABSENT = _absence(_ERR)
_SUCCESS_ONLY = re.compile(
    r"(?:所有(?:的)?请求|全部(?:的)?请求|每[笔条个]请求|全是|均为|都是|只有|只见|仅有|清一色|最高|不超过)"
    r"(?:均|都|全|只|仅)?(?:显示|返回|是|为|有|到)?(?:http)?(?:[1234]xx|200|成功|正常响应)(?:响应|状态码)?"
    + _END
)
_LOW_LEVEL = re.compile(
    r"(?:最高|只有|仅有|仅见)(?:级别|只是|只到|为|是|到)?(?:info|warn(?:ing)?|警告)(?:级别?)?" + _END
)


def screen_only(text):
    """Identify denials requiring context review. Never produce a suggested rewrite."""
    if not isinstance(text, str) or len(text) > 600:
        return None
    compact = unicodedata.normalize("NFKC", text).lower().replace(" ", "").replace("\t", "")
    for source, replacement in _ALIASES.items():
        compact = compact.replace(source, replacement)
    compact = re.sub(r"(?:服务端错误响应|服务器错误|服务端错误|状态码)\((500|5xx)\)", r"\1", compact)
    compact = re.sub(r"500(?:到|至|[-~])599(?:之间)?(?:\(含两端\))?", "5xx", compact)
    if _LIMIT.search(compact) or not re.search(
        r"前端|frontend|日志|logs?|请求|完成记录|访问记录|响应码|状态码|http|requesterror", compact
    ):
        return None
    if match := _STATUS_ABSENT.search(compact):
        return "http_5xx" if "5xx" in match[0] else "http_500"
    if _ERROR_ABSENT.search(compact) or _LOW_LEVEL.search(compact):
        return "paired_errors"
    if _SUCCESS_ONLY.search(compact) and re.search(r"响应|状态码|http|请求|访问日志", compact):
        return "http_5xx"
    return None
