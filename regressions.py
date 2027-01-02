"""Versioned, editorial, data-only fixtures shared by HTTP, MCP and task skills."""
import json
import re
import unicodedata
from hashlib import sha256

from fastapi import APIRouter, Query, Request
from fastapi.responses import Response

import core
import task_library

router = APIRouter()
BASE = core.BASE_URL
ROOT = core.ROOT / "fixtures" / "regressions"
# Keep published files immutable. Add a new revision to change a case.
VERSIONS = {int(p.stem[1:]): json.loads(p.read_text()) for p in ROOT.glob("v[0-9]*.json")}
VERSIONS[1].update(task_library.vectors())
LATEST = {key: version for version in sorted(VERSIONS) for key in VERSIONS[version]}


def _title_key(text):
    # Preserve punctuation and word boundaries. Only whole catalog titles
    # identify a case, never substrings or text from community questions.
    return " ".join(unicodedata.normalize("NFKC", text).casefold().split())


_TITLE_CASES = {}
for _slug, _version in LATEST.items():
    for _field in ("title", "title_zh"):
        _heading = _title_key(VERSIONS[_version][_slug][_field])
        if _heading:
            _TITLE_CASES.setdefault(_heading, set()).add(_slug)


SUITE_PATH = "/mcp/regression-tests"
SUITE_TOOLS = ("list_test_suites", "build_regression_suite")
SUITES = {
    "json-import": ("json-output","json-lines","large-id","empty-response"),
    "csv-to-sql": ("csv","csv-shape","excel-id","sql-exclude","sqlite-null"),
    "sql-reporting": ("reconcile","sql-latest","sql-exclude","pooled-rate","asof"),
    "api-sync": ("retry","retry-after","empty-response","checkpoint","merge-patch","query-param"),
    "calendar": ("ics-end","calendar-gap","local-day","timezone","epoch-unit"),
}
# Whole workflow requests are distinct from individual symptoms. Requiring the
# entire phrase prevents an unsupported qualifier from silently changing scope.
WORKFLOWS = {
    "csv-to-sql": r"csv (?:import )?(?:to|into) sql|csv\s*(?:导入|转入|转)\s*sql",
    "json-import": r"json (?:import|ingestion)|json\s*导入",
    "sql-reporting": r"sql report(?:s|ing)?|sql\s*报表",
    "api-sync": r"api sync(?:hroni[sz]ation)?|api\s*同步",
    "calendar": r"calendar|日历",
}


def requested_suite(query):
    text = " ".join(unicodedata.normalize("NFKC",query).casefold().replace("-", " ").split())
    test_words = r"(?:regression )?(?:tests?|test cases?|test suite|edge cases?)"
    zh_tests = r"(?:回归测试|测试用例|测试套件|边界用例)"
    for label, workflow in WORKFLOWS.items():
        topic = f"(?:{workflow})"
        if re.fullmatch(rf"(?:{test_words} for {topic}|{topic} {test_words}|{topic}\s*{zh_tests})[?？]?", text):
            return label
    return None


TASKS = {
    "find_regression_case": "Get data-only regression tests (inputs and expected outputs or rejection) before shipping a fix. Covers APIs, JSON, SQL, CSV, spreadsheets, citations, pricing, calendars and more. Use /v1/regressions for the catalog.",
    "find_counterexample": "Challenge a specific assumption with one failing input and its expected behavior. Use for edge cases, not general documentation.",
    "find_verified_solution": "Get a tested fix, scope limits and evidence URL for a supported failure without downloading all test inputs.",
    "find_similar_failure": "Match a symptom to known failure modes, returning candidate IDs and scope before choosing a test.",
    "check_solution_updates": "Check a saved case ID and version on a later task. Returns unchanged or the newer case. Do not poll.",
}

# Require a task context AND a failure signal. A common word alone isn't evidence.
RULES = {
    "http-denial": (r"\b(?:http|api)\b", r"\b403\b", r"same credentials|相同凭据|原凭据", r"retry|repeat|重试"),
    "accept-json": (r"\baccept\b", r"\bjson\b", r"q\s*=|quality|wildcard|通配符|权重"),
    "problem-status": (r"\bhttp\b|rfc\s*9457", r"problem(?:\+json| details)?\b", r"status", r"mismatch|differ|conflict|不一致|冲突"),
    "cookie-fields": (r"\bpython\b", r"\bset-cookie\b", r"multiple|repeated|get_all|多个|重复"),
    "invert-groups": (r"\bpython\b", r"\bdict(?:ionary)?\b|字典", r"invert|reverse|反转", r"duplicate values?|repeated value|重复值"),
    "first-max": (r"\bpython\b", r"\bmax(?:imum)?\b|最大值|highest value", r"index|索引", r"first|首次"),
    "partition-count": (r"\bsqlite3?\b", r"\bcount\b", r"partition|\bover\b", r"total|all rows|每组总|完整行数"),
    "ordered-concat": (r"\bsqlite3?\b", r"group_concat", r"order|sort|排序|有序", r"position|序号|位置"),
    "split-captures": (r"\bpython\b", r"\bsplit\b", r"keep|include|preserve|保留", r"delimiter|separator|分隔符"),
    "dedent-block": (r"\bpython\b", r"\bdedent\b", r"indent|缩进"),
    "csv-line-num": (r"\bcsv\b", r"line_num|physical (?:end(?:ing)? )?line|end line numbers?|物理行号|结束行号", r"record|rows?|记录"),
    "quoted-tsv": (r"\btsv\b|tab.separated", r"quot|引号", r"\bpython\b|csv\.reader"),
    "compact-json": (r"\bpython\b", r"\bjson\b", r"compact|紧凑|separators", r"spaces?|separators|空格"),
    "missing-key": (r"\bpython\b", r"\bdict\b|字典", r"missing keys?|缺键|键不存在", r"\bnone\b|null"),
    "sql-except": (r"\bsqlite3?\b", r"\bexcept\b", r"null|distinct|duplicates?|差集"),
    "before-dash": (r"\bsqlite3?\b", r"first (?:dash|hyphen)|第一个横杠", r"before|prefix|前内容|之前"),
    "next-row": (r"\bsqlite3?\b", r"\blead\b", r"next|following|下一行", r"group|partition|分组"),
    "adjacent-pairs": (r"\bpython\b", r"\bpairwise\b", r"adjacent|consecutive|overlapping|相邻"),
    "nonempty-all": (r"\bpython\b", r"\ball\b", r"empty|空列表", r"true|fail|真|reject"),
    "all-suffixes": (r"\bpathlib\b|pureposixpath", r"suffixes|全部后缀|all extensions", r"multiple|all |tar\.gz|全部"),
    "csv-space": (r"\bcsv\b", r"skipinitialspace|(?:initial )?spaces? (?:after|following)|逗号后的?空格", r"skip|ignore|跳过|忽略"),
    "json-unicode": (r"\bpython\b", r"\bjson\b", r"ensure_ascii|unicode|chinese|中文", r"escap|ensure_ascii|转义"),
    "first-value": (r"\bsqlite3?\b", r"\bcoalesce\b", r"non[ -]?null|empty string|非空|空字符串"),
    "exists-match": (r"\bsqlite3?\b", r"\bexists\b", r"customer|客户", r"orders?\b|订单"),
    "top-per-group": (r"\bsqlite3?\b", r"row_number|按分数", r"\btop (?:n|[0-9]+|rows)\b|每组前", r"per (?:group|category)|每组"),
    "strict-date": (r"\bpython\b", r"yyyy-mm-dd", r"strict|exact|validate|严格|校验"),
    "url-bytes": (r"\bpython\b|urllib", r"\burl\b|unquote_to_bytes", r"percent decod|unquote_to_bytes|百分号解码", r"bytes|字节"),
    "choose-pairs": (r"\bpython\b", r"\bcombinations\b|unordered pairs|无序对", r"pairs|two elements|无序对"),
    "flatten-one": (r"\bpython\b", r"flatten|展开", r"one level|一层", r"lists?|chain\.from_iterable|列表"),
    "bag-common": (r"\bpython\b", r"\bcounter\b|multiset", r"intersection|common elements|交集", r"counts?|multiplicity|重复"),
    "dict-extra": (r"\bpython\b", r"dictwriter", r"extra|unknown|unexpected|多余"),
    "byte-count": (r"\bpython\b", r"utf-?8", r"bytes?|字节", r"length|count|长度"),
    "rank-gap": (r"\bsqlite3?\b", r"\brank(?:ing)?\b|排名", r"with gaps?|1[, ]+1[, ]+3|skip positions|跳号"),
    "page-offset": (r"\bsqlite3?\b", r"\blimit\b", r"\boffset\b", r"paginat|分页", r"scores?|同分"),
    "json-keys": (r"\bpython\b", r"\bjson\b|object_pairs_hook", r"duplicate|repeated|重复", r"\bkeys?\b|property names?|键"),
    "zip-fill": (r"\bpython\b", r"\bzip\b|zip_longest", r"pad|fill|补齐", r"none|null"),
    "weighted-mean": (r"\bpython\b", r"\bweighted\b|加权", r"average|mean|平均"),
    "fold-space": (r"\bpython\b", r"whitespace|空白", r"collapse|normalize|one space|折叠"),
    "day-index": (r"\bpython\b", r"day of (?:the )?year|tm_yday|一年中的第几天"),
    "intersect": (r"\bsqlite3?\b", r"\bintersect\b|交集", r"distinct|common|intersection|去重"),
    "pad-code": (r"\bpython\b", r"\bids?\b|codes?|编号", r"zfill|leading zeros?|zero.pad|pad.*with zeros|补[零0]", r"pad|fill|width|宽度|不够.{1,4}位"),
    "write-csv": (r"\bpython\b", r"\bcsv\b", r"csv\.writer|(?:write|export|save).*csv|写入|导出|生成\s*csv", r"comma|quote|newline|line break|逗号|引号|换行"),
    "ascii-digits": (r"\bpython\b", r"unicode|unicodedata|fullwidth|全角", r"decimal|十进制", r"ascii"),
    "form-list": (r"\bpython\b", r"urlencode|url query encode|编码成重复查询参数", r"list|multiple values|列表", r"repeated|same key|重复|doseq"),
    "url-host": (r"\bpython\b", r"\burl\b|urlsplit", r"host ?name|主机名", r"\bports?\b|端口|brackets"),
    "null-equal": (r"\bsqlite3?\b", r"\bnull\b|nullable|空值", r"equality|both|相等", r"two (?:nullable )?columns|两列"),
    "filter-count": (r"\bsqlite3?\b", r"\bfilter\b", r"\bcount\b|统计", r"filter\s*\(?\s*where|condition|按条件"),
    "population-var": (r"\bpython\b", r"population|总体", r"variance|方差"),
    "cartesian": (r"\bpython\b", r"cartesian product|itertools\.product|笛卡尔积", r"lists?|列表"),
    "from-week": (r"\bpython\b", r"\biso\b|fromisocalendar", r"week|周数|周年", r"to (?:calendar )?date|date from|to a (?:calendar )?date|转为公历日期|转日期"),
    "drop-key": (r"\bpython\b", r"\burl\b", r"remove|delete|drop|删除|移除", r"(?:specific|single|named|one) (?:query )?parameter|parameter by name|指定(?:查询)?参数|单个参数"),
    "lag-percent": (r"\bsqlite3?\b", r"\blag\b|(?:previous|prior) row|上一行", r"percent|百分比", r"growth|change|difference|增长|变化"),
    "literal-sub": (r"\bpython\b", r"\bre\.(?:sub|escape)\b", r"replac|替换", r"literal|backslash|原样|反斜杠"),
    "tile-rows": (r"\bsqlite3?\b", r"\bntile\b", r"bucket|group|分桶"),
    "glob-case": (r"\bsqlite3?\b", r"\bglob\b", r"case[ -]sensitiv|区分大小写", r"prefix|starts? with|前缀"),
    "stock-delta": (r"\bpython\b", r"\bcounter\b|(?:stock|inventory).*demand|demand.*(?:stock|inventory)|库存.*需求", r"subtract|minus|相减|减去", r"negative|负数|负库存"),
    "mode-ties": (r"\bpython\b", r"\bmultimode\b|most frequent|出现最多", r"ties|tied|all modes|众数|并列|multimode.*most frequent"),
    "square-floor": (r"\bpython\b", r"\bisqrt\b|floor.*integer|integer.*(?:floor|round(?:ed)? down)|整数.*向下取整", r"square root|平方根"),
    "base64-check": (r"\bpython\b", r"\bb64decode\b", r"validat|strict|校验|严格"),
    "page-ceil": (r"\bpython\b", r"\bceil(?:ing)? division|向上取整除法|(?:how many|number of|total) pages|page count|计算总页数|最少页数", r"integer|without float|整数|pagination|page size|(?:rows|items) per page|每页容量|每页条数"),
    "drop-query": (r"\bpython\b", r"\burl\b", r"fragment|anchor|片段|锚点", r"(?:remove|strip|drop|删除|移除|去掉)\s*(?:(?:the|all|url|entire)\s+)*(?:query|查询)", r"keep|preserv|without losing|保留"),
    "decimal-text": (r"\bpython\b", r"\bjson\b", r"\bdecimal\b", r"dumps|serializ|encode|序列化", r"\bstring\b|字符串"),
    "accurate-sum": (r"\bpython\b", r"\bfsum\b", r"\bsum|float|cancellation|浮点|抵消"),
    "null-last": (r"\bsqlite3?\b", r"\bnulls?\b", r"\blast\b|最后|末尾", r"order by|ascending|升序"),
    "count-unique": (r"\bsqlite3?\b", r"\bcount\b", r"\bdistinct\b", r"\bnull\b|空值"),
    "lag-delta": (r"\bsqlite3?\b", r"\blag\b", r"previous|prior|上一行", r"difference|delta|subtract|change|差值|作差"),
    "mixed-sort": (r"\bpython\b", r"sort|排序", r"score|分数", r"name|姓名", r"ascending|升序", r"descending|降序"),
    "literal-regex": (r"\bpython\b", r"re\.escape", r"literal|字面量", r"regex|正则"),
    "right-split": (r"\bpython\b", r"rsplit", r"colon|冒号", r"last|final|right|最后"),
    "weekday-iso": (r"\bpython\b", r"\bisoweekday\b", r"sunday|星期天|周日", r"\b7\b"),
    "json-media": (r"content-type|media type|媒体类型", r"application/json\b|\bjson\b", r"charset|parameter|参数"),
    "url-defrag": (r"\bpython\b", r"\burl\b", r"fragment|urldefrag|片段", r"remove|strip|urldefrag|去掉|移除"),
    "path-quote": (r"\bpython\b", r"quote|escape|encode|编码", r"path segment|路径段", r"slash|斜杠"),
    "json-money": (r"\bpython\b", r"\bjson\b", r"parse_float|\bdecimal\b", r"precision|digits|精度"),
    "empty-sum": (r"\bsqlite3?\b", r"\bsum\b", r"\bnull\b", r"empty|no rows|空表|空集|无记录"),
    "concat-null": (r"\bsqlite3?\b", r"concatenat|拼接|\|\|", r"\bnull(?:able)?\b|空值"),
    "dense-place": (r"\bsqlite3?\b", r"\bdense_rank\b|dense rank|不跳号", r"scores?|ties?|tied|gaps?|并列"),
    "partial-batch": (r"\bpython\b", r"\bbatche[ds]\b", r"incomplete|remainder|不足|尾批"),
    "signed-byte": (r"\bpython\b", r"int\.from_bytes", r"little.endian|小端", r"\bsigned\b|有符号"),
    "even-median": (r"\bpython\b", r"\bmedian\b|中位数", r"\beven\b|偶数"),
    "null-filter": (r"\bsqlite3?\b", r"\bis\s*null\b|(?<![!<>])=\s*null\b|字段为空值"),
    "having-groups": (r"\bsqlite3?\b", r"\bcount\b", r"\bhaving\b", r"group|misuse|aggregate|分组|聚合"),
    "unix-day": (r"\bsqlite3?\b", r"unixepoch|unix (?:time|seconds)|时间戳", r"\bdate\b|日期", r"seconds|unixepoch|秒"),
    "keep-zero": (r"\bpython\b", r"\bnone\b", r"remove|drop|filter|strip|过滤", r"zero|false|\b0\b|保留零"),
    "line-breaks": (r"\bpython\b", r"splitlines|split text lines", r"crlf|final newline|trailing newline|换行"),
    "bool-flag": (r"\bpython\b", r"\bbool(?:ean)?\b|布尔", r"\bfalse\b", r"string|字符串"),
    "first-equals": (r"\bpython\b", r"first equal|第一个等号", r"key|value|键值", r"split|partition|分割"),
    "caseless": (r"\bpython\b", r"\bcasefold\b", r"lower|compare|comparison|insensitive|大小写"),
    "month-end": (r"\bpython\b", r"monthrange|last (?:calendar )?day of (?:the )?month", r"last|final day|最后一天"),
    "bisect-range": (r"\bpython\b", r"bisect", r"inclusive|闭区间", r"count|数量|统计"),
    "union-all": (r"\bsql(?:ite)?\b", r"\bunion\b", r"duplicate|keep all|preserve|重复|去重|丢失"),
    "like-literal": (r"\bsqlite\b", r"\blike\b", r"escape|literal|actual|转义|字面", r"percent|underscore|%|下划线|百分号"),
    "group-runs": (r"\bitertools\b", r"\bgroupby\b", r"consecutive|adjacent|unsorted|same key|repeated|不连续|相同键"),
    "unique-order": (r"\bpython\b", r"\blist\b|strings?|列表", r"dedup|duplicate|unique|去重", r"order|first.seen|顺序|首次出现"),
    "decimal-tie": (r"\bpython\b", r"decimal|2\.675", r"round|halfway|half.up|四舍五入|舍入", r"half|tie|2\.675|中点|四舍五入"),
    "elapsed-seconds": (r"\btimedelta\b", r"seconds|秒", r"negative|ignores? days|over 24|total_seconds|跨天|负数|总秒数"),
    "leap-parse": (r"\bstrptime\b|\bpython\b", r"leap day|feb(?:ruary)?\s*29|02/29|2\s*月\s*29", r"without (?:a )?year|no year|year omitted|缺少年份|没有年份|不带年份|省略年份"),
    "html-entities": (r"\bpython\b", r"\bhtml\b", r"unescape|entit|character references?|实体", r"once|double|nested|一层|一次|双重"),
    "file-ext": (r"\bsplitext\b|\bpython\b", r"splitext|extension|suffix|扩展名", r"hidden|dotfiles?|leading dots?|bashrc|隐藏文件|多个点"),
    "lookup-exact": (r"\bvlookup\b", r"exact|false|精确", r"approximate|missing|nearest|wrong|找不到|错误|相邻"),
    "excel-phantom": (r"\bexcel\b|\bxlsx\b", r"1900|serial\s*60|序列号\s*60", r"leap|feb(?:ruary)?\s*29|serial\s*60|闰年|序列号\s*60|2月29"),

    "running-total": (r"\bsql(?:ite)?\b|窗口函数", r"running (?:sum|total|balance)|cumulative|累计|累加",
                      r"duplicate dates?|same (?:date|day)|peers?|ties|tied|rows vs range|重复日期|同一?日|同一天"),
    "integer-ratio": (r"\bsqlite\b", r"integer|整数", r"division|divid|相除|除法", r"\bzero\b|\b0\b|ratio|real\b|decimal|小数|比例|截断"),
    "sheet-column": (r"\b(?:excel|xlsx)\b", r"column (?:number|index)|列号|第\s*\d+\s*列", r"letters?|字母|\bxfd\b"),
    "workdays": (r"\bnetworkdays\b",r"workdays?|business days?|inclusive|holidays?|工作日|首尾|节假日"),
    "iso-week": (r"\bpython\b", r"\biso(?:[ -]?8601)?\b|isocalendar|%v", r"week|周数|周报|周号|跨年", r"year|january|december|年|%y"),
    "form-plus": (r"\bpython\b|urllib", r"unquote_plus|plus sign|literal plus|加号|\bunquote\b(?=.*(?:slash|斜杠))|(?:slash|斜杠).*\bunquote\b",r"path|\bunquote_plus\b|space|空格|路径"),
    "xml-namespace": (r"\belementtree\b",r"findall|find\(|找不到",r"xmlns|namespace|命名空间"),
    "utf8-stream": (r"\bpython\b|codecs", r"\butf[ -]?8\b", r"chunk|incremental|stream|跨块|分块|增量|流式",
                    r"decode|decoding|split|multibyte|unexpected end|解码|截断"),
    "regex-groups": (r"\bpython\b|\bre\.findall\b",r"\bfindall\b",r"captur|group|tuple|捕获|分组|元组",r"(?:full|whole) match|only returns?|只返回|完整匹配"),
    "left-filter": (r"\bleft (?:outer )?join\b|左(?:外)?连接", r"\bwhere\b|predicate|filter|条件|过滤",
                    r"drop|los[et]|disappear|missing|unmatched|no match|inner join|keep all|消失|丢失|保留|内连接"),
    "natural-sort": (r"\bpython\b", r"file ?names?|文件名", r"sort|order|排序", r"number|natural|numeric|digit|数字|自然"),
    "utc-offset": (r"\bpython\b", r"\butc\b", r"offset|astimezone|tzinfo|偏移",
                   r"convert|astimezone|replace|转换|转为|转成"),
    "sql-count": (r"\bsql(?:ite)?\b", r"\bcount\b", r"\bnulls?\b|空值"),
    "json-finite": (r"json(?:\.loads?)?\b", r"\bnan\b|\binfinity\b|non[ -]?finite|无穷大|非有限",
                    r"loads?\b|decod|pars|reject|解析|拒绝|读取"),
    "exact-suffix": (r"\brstrip\b|\bremovesuffix\b", r"suffix|extension|filename|后缀|扩展名|文件名"),
    "ocr-columns": (r"\bocr\b|tesseract|扫描", r"(?:two|2)[ -]?column|left column|双栏|两栏|左右栏",
                    r"reading order|interleav|column first|read left|阅读顺序|交错|先左后右"),
    "unicode-nfc": (r"unicode|\bnfc\b|canonical(?:ly)? equivalent|组合字符",
                    r"combin|decompos|accent|normaliz|normalis|重音|规范化|规范等价"),
    "relative-url": (r"\burljoin\b|relative links?|relative urls?|相对链接|相对网址",
                     r"trailing slash|last (?:path )?segment|directory|base url|末尾斜杠|最后一段|基础网址|目录"),
    "excel-date": (r"\b(?:excel|xlsx|workbooks?)\b|工作簿", r"date|serial|日期|序列号", r"190[04]|1,?462|four years?|4 years?|四年|日期系统|date system"),
    "json-pointer": (r"json[ -]?(?:pointer|指针)|rfc ?6901", r"~[01]|tilde|slash|escap|array index|斜杠|波浪号|转义|数组下标"),
    "zip-length": (r"\bzip\b", r"\bstrict\b|lists?|iterables?|sequences?|zip\s*\(|列表|两列|迭代", r"\bstrict\b|different lengths?|unequal|mismatch|truncat|shorter list|长度不|丢数据|截断"),
    "retry-after": (r"\b429\b|retry[- ]after|限流", r"retry[- ]after|delay|header|wait|date|等多久|日期|秒数|延迟"),
    "empty-response": (r"\b204\b|no content|空响应|空正文", r"expecting value|json|decode|response|解析"),
    "json-lines": (r"jsonl\b|ndjson|json lines|每行.{0,6}json|json\.loads|逐行.{0,5}json", r"extra data|line \d+|bad line|invalid line|坏行|多行|哪一行"),
    "merge-patch": (r"\bpatch\b|合并补丁|rfc ?7396", r"null|merge.patch|missing field|删除|缺失"),
    "sql-exclude": (r"\bnot\s+in\b|anti.join|排除|not exists", r"null|空值|子查询|返回零行"),
    "sql-latest": (r"\bsql(?:ite)?\b|row_number|窗口函数", r"\b(?:latest|newest|most recent|ties?|tied)\b|最新|时间相同"),
    "local-day": (r"local day|local midnight|零点|午夜|自然日|按天统计|一天", r"\bdst\b|new york|daylight saving|23 hours|25 hours|夏令时|纽约"),
    "large-id": (r"json|javascript|js\b|前端", r"safe.integer|large integer|bigint|precision|末位|大整数|精度"),
    "excel-id": (r"excel|power query", r"leading zero|zero.padd|initial zeros|zeros at the start|前面的零|前导零|邮编|postal code|zip code|开头的零|首位零"),
    "csv-shape": (r"csv|dictreader", r"(?:columns|headers?).{0,23}same name|字段名字一样|identical (?:names|headers)|duplicate (?:column|header)|uneven|ragged|missing column|extra column|表头重复|重复列|同名列|列数"),
    "ics-end": (r"\bics\b|icalendar|dtend|vevent", r"all.day|dtend|少一天|全天|结束日期"),
    "mail-body": (r"email|mail|mime|multipart|get_body|邮件", r"attachment|alternative|plain text|html|纯文本|正文|附件"),
    "markdown-table": (r"markdown|gfm|表格", r"\bpipe|vertical bar|竖线|错列"),
    "pooled-rate": (r"conversion rate|percentage|转化率|百分比", r"overall|weighted|average|denominator|平均|分母|总体|汇总"),
    "doi-key": (r"\bdoi\b", r"dedup|citation|case.insensitive|same article|normalize|bibliograph|去重|大小写|归一"),
    "page-quote": (r"pdf|citation|论文|引文", r"\bquote|quotation|page number|page reference|页码|逐字|引用定位"),
    "unit-price": (r"\bkg\b|per kilo|per gram|公斤|千克|克重|每克", r"price|cost|shipping|pack|价格|单价|邮费|运费|比价"),
    "hotel-total": (r"hotel|lodging|airbnb|check.out date|checkout date|酒店|民宿", r"nightly|nights|cleaning fee|stay total|总价|清洁费|几晚"),
    "asof": (r"\bas[ -]?of\b|future data|last published|backward lookup|历史报价|未来数据", r"lookup|timestamp|price|quote|时间|对齐|报价"),
    "offer-sku": (r"\bsku\b|productgroup", r"offer|stock|in.?stock|有货|变体|variant|库存|规格|最低价"),
    "calendar-gap": (r"calendar|freebusy|appointments|busy intervals|日历|忙碌", r"free time|free slot|availability|overlap|merge|空闲|重叠|合并"),
    "epoch-unit": (r"timestamp|unix|epoch|时间戳", r"milliseconds?|\bms\b|out of range|毫秒|越界"),
    "grading": (r"isclose|float|浮点|判题", r"near zero|tolerance|abs_tol|1e-\d+|rel_tol|接近零|相对误差|绝对误差"),
    "query-param": (r"urllib|query param|query string|parse_qsl|查询参数", r"repeated|duplicate|blank|empty|no value|multiple values|重复键|空值|多值"),
    "json-output": (r"json(?![l5])|模型输出", r"fenc|markdown|backtick|brace|duplicate key|llm|围栏|代码块|反引号|括号|重复键|大模型"),
    "reconcile": (r"\bjoins?\b|连接|关联", r"gmv|\bsum\b|total|revenue|orders?\b|double|duplicate|重复|金额|订单|汇总"),
    "checkpoint": (r"paginat|cursor|checkpoint|分页|游标|断点", r"stale|replay|restart|recover|crash|resume|sync|中断|重放|重跑|同步|覆盖"),
    "timezone": (r"\bdst\b|daylight saving|new york|夏令时|纽约", r"fall|ambiguous|fold|clock|twice|1:30|重复|两个|回拨|歧义"),
    "translation": (r"translat|locali[sz]|i18n|翻译|译文", r"placeholder|format field|变量|占位符"),
    "sqlite-null": (r"sqlite|upsert", r"upsert|on conflict|冲突更新|保留原值", r"\bnull\b|coalesce|空值"),
    "csv": (r"\bcsv\b|csv文件|csv[中带的]", r"line break|newline|multiline|quote|换行|跨行|引号"),
    "retry": (r"\bpost\b|idempoten|重试|幂等", r"retri|retry|duplicate|timed? out|timeout|lost response|twice|重复|超时|丢失"),
}


# Same keywords, different task. Apply these exclusions to both case routing
# and the corresponding editorial result, never to community answers.
_CONFLICTS = {
    "http-denial": r"vendor|provider.specific|oauth|bypass|绕过|厂商",
    "accept-json": r"vendor|charset|problem\+json|quoted|profile|带参数|厂商",
    "problem-status": r"vendor code|grpc|业务码",
    "cookie-fields": r"combined|merged|folded|cookiejar|合并",
    "invert-groups": r"unhashable|list values|nested|不可哈希|嵌套",
    "first-max": r"numpy|pandas|nan|last index|one.based|最后|从一开始",
    "partition-count": r"distinct|unique|filter|exclude|去重|过滤|排除",
    "ordered-concat": r"distinct|unique|duplicates removed|3\.4[0-3]\b|去重",
    "split-captures": r"quoted|escaped|csv|whitespace|引号|转义|空白",
    "dedent-block": r"mixed tabs|expandtabs|tab width|制表符",
    "csv-line-num": r"start line|starting line|byte offset|起始行|字节偏移",
    "quoted-tsv": r"backslash|ignore quotes|disable quoting|反斜杠|忽略引号",
    "compact-json": r"pretty.print|canonical|sort keys|排序|规范化",
    "missing-key": r"replace none|none as missing|nested key|嵌套|也替换",
    "sql-except": r"except all|keep duplicates|multiset|保留重复",
    "before-dash": r"after (?:the )?first|last dash|return null|返回空值|横杠后",
    "next-row": r"skip null|ignore null|second next|跳过空值|下两行",
    "adjacent-pairs": r"disjoint|non.overlapping|wrap ?around|circular|不重叠|首尾相连",
    "nonempty-all": r"generator|async|生成器|允许为空",
    "all-suffixes": r"hidden file|dotfile|leading dot|trailing dot|隐藏文件|尾点",
    "csv-space": r"(?:trim|strip|remove) trailing|skip tabs|删除尾|跳过制表",
    "json-unicode": r"ascii.only|force ascii|ensure_ascii\s*=?\s*true|仅限\s*ascii",
    "first-value": r"upsert|on conflict|冲突更新|保留原值|skip (?:empty|blank)|treat empty .* as null|跳过空串|忽略空字符串",
    "exists-match": r"not exists|without orders|no orders|every order|每笔订单|无订单|没有订单",
    "top-per-group": r"include (?:all )?ties|with ties(?! broken)|keep (?:all )?ties|保留并列|包含并列",
    "strict-date": r"accept compact|allow single|time ?zones?|允许紧凑|允许单",
    "url-bytes": r"decode twice|plus (?:as|to) space|form data|二次解码|加号转空格",
    "choose-pairs": r"with replacement|distinct values|unique values|可重复选|按值去重",
    "flatten-one": r"all levels|recursively|full depth|全部层|递归展开",
    "bag-common": r"maximum counts?|preserve (?:input|original) order|最大次数|原顺序",
    "dict-extra": r"ignore|discard|忽略|丢弃",
    "byte-count": r"with (?:a )?bom|utf-?16|grapheme|字素|包含签名",
    "rank-gap": r"dense|without gaps|no gaps|partition|ascending|不跳号|分组|升序",
    "page-offset": r"keyset|cursor|concurrent|mutable|changing rows|游标|并发",
    "json-keys": r"keep (?:first|last|all)|allow duplicate|case.insensitive|保留|允许重复|忽略大小写",
    "zip-fill": r"\bstrict\b|reject|fill with zero|严格|拒绝",
    "weighted-mean": r"rolling|moving|geometric|exponential|滑动|几何|指数",
    "fold-space": r"(?:keep|preserve).*(?:line|tab)|保留换行",
    "day-index": r"fiscal|business day|zero.based|to (?:a )?date|财年|工作日|从零",
    "intersect": r"multiset|intersect all|retain duplicates|keep duplicates|保留重复",
    "excel-id": r"trailing zero|zeros at the end|末尾的?零",
    "pad-code": r"excel|truncate to|negative|signed|截断为|负数|带符号",
    "write-csv": r"reader|parse csv|semicolon|tab.delimited|quote.all|读取|分号|全部加引号",
    "ascii-digits": r"roman|fractions?|superscript.*(?:accept|convert)|(?:accept|convert).*superscript|罗马|分数|接受上标",
    "form-list": r"comma.separated|parse_qsl|signed url|bracket notation|逗号分隔|签名|方括号",
    "url-host": r"registrable|public suffix|subdomain only|including port|with port number|注册域|包含端口",
    "null-equal": r"not equal|inequality|join|case.insensitive|不相等|连接|忽略大小写",
    "filter-count": r"distinct|group by|per group|over\s*\(|join|去重|分组|窗口|连接",
    "population-var": r"weighted|rolling|grouped|加权|滚动|分组",
    "cartesian": r"without repetition|permutations?|corresponding|pairwise|unique combinations|不重复|排列|一一对应",
    "from-week": r"sunday.start|fiscal|non.iso|财年|周日开始",
    "drop-key": r"signed|only (?:the )?first|by value|case.insensitive|只删第一个|签名|按值|忽略大小写",
    "lag-percent": r"\b(?:partition|per group|lead|next|first row|absolute change)\b|每组|分组|下一行|首行相比",
    "literal-sub": r"expand (?:capture|backref)|first (?:match|occurrence) only|capture group substitution|展开分组|只替换首个",
    "tile-rows": r"partition|per group|\b(?:ties?|tied|peers?)\b|(?:equal|same) (?:values|scores)|分区|每组|同分|相同值|并列",
    "glob-case": r"case.insensitive|wildcard|asterisk|bracket|不区分|忽略大小写|通配符|星号",
    "stock-delta": r"discard|drop negative|positive only|remove negative|去掉负|只保留正",
    "mode-ties": r"sorted|alphabetic|smallest|numeric order|升序|字母序|最小值",
    "square-floor": r"negative|ceil|round(?:ed)? up|floating point input|负数|向上取整",
    "base64-check": r"urlsafe|url.safe|ignore whitespace|canonical|忽略空白|规范编码",
    "page-ceil": r"negative|decimal|at least one|minimum one|page index|负数|至少一页|小数输入",
    "drop-query": r"utm_|specific parameter|single parameter|remove (?:the )?fragment|删除片段|指定参数|单个参数",
    "decimal-text": r"parse_float|loads|as (?:a )?number|unquoted|数字类型|反序列化",
    "accurate-sum": r"decimal|nan|infinity|complex|复数|无穷|非有限",
    "null-last": r"\bdesc(?:ending)?\b|nulls first|降序|放最前",
    "count-unique": r"\b(?:groups?|having|over|join|including null|include null)\b|计入空值|分组|连接|组内|每组",
    "lag-delta": r"\b(?:partition|per group|percent|percentage|next|lead)\b|每组|分组|百分比|下一行",
    "mixed-sort": r"name (?:in )?descending|descending (?:by )?name|score (?:in )?ascending|ascending (?:by )?score|case.insensitive|locale|姓名降序|分数升序|忽略大小写",
    "literal-regex": r"re\.sub|replacement|替换",
    "right-split": r"\b(?:url|ipv6|escaped|quoted)\b|转义|引号|网址",
    "weekday-iso": r"sunday (?:as )?0|星期天为零|周日为零",
    "json-media": r"\+json|vendor|accept header|通配",
    "url-defrag": r"preserve (?:the )?fragment|keep (?:the )?fragment|保留片段",
    "path-quote": r"unquote|decode|already encoded|解码|已编码",
    "json-money": r"parse_int|javascript|bigint|serialization|dumps|序列化",
    "empty-sum": r"group by|window|join|分组|窗口|连接",
    "concat-null": r"group_concat|string_agg|group by|aggregate|聚合|分组",
    "dense-place": r"partition by|per group|每组|分组|ascending|升序",
    "partial-batch": r"\b(?:strict|pad|discard|reject|async)\b|填充|丢弃|异步",
    "signed-byte": r"big.endian|unsigned|(?:8|24|32|64)[ -]?bit\b|大端|无符号|(?:8|24|32|64)位",
    "even-median": r"weighted|median_low|median_high|pandas|numpy|nan|加权|缺失",
    "ics-end": r"monthrange|last business day|最后一个工作日",
    "sql-exclude": r"\bnone\b.{0,45}\blist\b|\blist\b.{0,45}\bnone\b",
    "null-filter": r"\b(?:join|count|sum|group|order|upsert|update|coalesce|not(?! equal)|having|delete|distinct)\b|排序|聚合|分组|连接|非空|更新",
    "having-groups": r"\b(?:distinct|join|window|sum|null|over)\b|去重|连接|窗口|空值",
    "unix-day": r"milliseconds?|localtime|timezone|local date|毫秒|本地|时区",
    "keep-zero": r"\b(?:pandas|numpy|nan|recursive|nested|dictionary|dict)\b|递归|嵌套|字典",
    "line-breaks": r"\b(?:csv|jsonl|keepends|bytes)\b|保留换行符",
    "bool-flag": r"\b(?:json|yaml|yes|no|numeric|integers?|argparse)\b|数字|整数",
    "first-equals": r"\b(?:url|query|quoted|escaped|dotenv|shell)\b|引号|转义|网址",
    "caseless": r"\b(?:locale|turkish|nfc|nfkc|normalize|normalization|regex)\b|土耳其|规范化|正则",
    "month-end": r"business|working day|pandas|工作日|节假日",
    "bisect-range": r"unsorted|descending|exclusive|half.open|降序|未排序|半开",
    "union-all": r"\b(?:join|intersect|except|recursive)\b|递归|交集|差集",
    "like-literal": r"\b(?:glob|regexp|collation|case sensitive|unicode)\b|区分大小写|正则",
    "group-runs": r"pandas|polars|consecutive only|仅连续",
    "unique-order": r"\b(?:nested|dicts|dictionaries|objects|unhashable|case.insensitive|last occurrence)\b|嵌套|字典列表|忽略大小写|最后一次",
    "decimal-tie": r"half[ _-]?even|banker|toward zero|three places|取偶|向零|三位",
    "elapsed-seconds": r"\b(?:dst|microseconds?|timezone|milliseconds?)\b|时区|夏令时|毫秒|微秒",
    "leap-parse": r"\b(?:excel|pandas)\b|每年提醒",
    "html-entities": r"remove tags|strip tags|saniti[sz]|去标签|移除标签",
    "file-ext": r"compound|all suffix|\bpathlib\b|全部后缀|复合后缀",
    "lookup-exact": r"\b(?:wildcards?|xlookup|fuzzy|last match)\b|通配符|模糊|最后一条",
    "excel-phantom": r"1904|strptime|without (?:a )?year|没有年份|\b(?:time|fraction|decimal)\b|时分秒|小数",

    "running-total": r"bisect|\b(?:moving|rolling|sliding|distinct|last \d+)\b|滑动|滚动|最近\d+",
    "integer-ratio": r"\b(?:modulo|remainder|exact|floor|round)\b|取余|精确|四舍五入",
    "sheet-column": r"letters? (?:back )?to (?:a )?(?:column )?(?:index|number)|字母转列号|zero[ -]based|从零开始",
    "workdays": r"networkdays[.]intl|custom weekend|weekend shifts?|自定义周末|调休|补班|逆序",
    "iso-week": r"\b(?:fiscal|sunday|fromisocalendar)\b|财年|周日开始|反推",
    "form-plus": r"\b(?:urlencode|quote_plus|base64|double decode)\b|二次解码|表单编码输出",
    "xml-namespace": r"strip namespace|ignore namespace|nested|descendants?|忽略命名空间|嵌套|全部后代",
    "utf8-stream": r"\b(?:utf[ -]?16|latin[ -]?1|gbk|encode|encoding detection)\b|转码|检测编码",
    "regex-groups": r"\b(?:overlap\w*|lookahead|named groups?|nested)\b|重叠|前瞻|命名组|嵌套",
    "natural-sort": r"\b(?:versions?|decimals?|signed|modification|mtime|by size|sql)\b|版本|小数|修改时间|文件大小",
    "utc-offset": r"\b(?:epoch|unix|milliseconds?|dst|zoneinfo)\b|夏令时|毫秒|时区数据库",
    "left-filter": r"\b(?:pandas|polars)\b",
    "sql-count": r"\bdistinct\b|\bjoin\b|\bover\s*\(|去重|连接|窗口函数",
    "json-finite": r"\b(?:dumps?|seriali[sz]e|encoder?|jsonl|ndjson|javascript)\b|序列化|编码输出",
    "exact-suffix": r"\b(?:bytes|whitespace|prefix|regex)\b|空白|前缀|正则",
    "reconcile": r"\bhaving\b|\burljoin\b|\b(?:join strings?|string join|str\.join|join paths?|path\.join)\b|拼接字符串",
    "ocr-columns": r"first equals|第一个等号|three[ -]?column|三栏|旋转|rotation",
    "unicode-nfc": r"\b(?:payment|card reader|contactless|nfkc|nfkd)\b|支付|门禁|读卡器",
    "relative-url": r"percent[- ]decod|url decode|百分号解码",
    "zip-length": r"padding|pad missing|补齐|\bzip[- ]?codes?\b|\b(?:archive|compress|unzip|checksum)\b|压缩|邮编|邮政编码",
    "excel-date": r"1900.{0,12}(?:leap|feb(?:ruary)?\s*29|闰年)|1900[-/]0?2[-/]29|serial (?:number )?60\b",
    "json-pointer": r"\bcss\b|mouse pointer|鼠标指针",
}


# Indexing full code examples adds generic matches for "year", "count",
# "rows" and "NULL". For specific searches require the actual operation.
_TOPIC = {
    "http-denial": RULES["http-denial"][1],
    "accept-json": RULES["accept-json"][0],
    "problem-status": RULES["problem-status"][1],
    "cookie-fields": RULES["cookie-fields"][1],
    "invert-groups": RULES["invert-groups"][2],
    "first-max": RULES["first-max"][1],
    "partition-count": RULES["partition-count"][2],
    "ordered-concat": RULES["ordered-concat"][1],
    "split-captures": RULES["split-captures"][3],
    "dedent-block": RULES["dedent-block"][1],
    "csv-line-num": RULES["csv-line-num"][1],
    "quoted-tsv": RULES["quoted-tsv"][0],
    "compact-json": RULES["compact-json"][2],
    "missing-key": RULES["missing-key"][2],
    "sql-except": RULES["sql-except"][1],
    "before-dash": RULES["before-dash"][1],
    "next-row": RULES["next-row"][1],
    "adjacent-pairs": RULES["adjacent-pairs"][1],
    "nonempty-all": r"(?=.*\ball\b).*(?:empty (?:list|iterable)|空列表)",
    "all-suffixes": RULES["all-suffixes"][1],
    "csv-space": RULES["csv-space"][1],
    "json-unicode": r"ensure_ascii|(?=.*\bjson\b).*(?:unicode|chinese|中文)",
    "first-value": RULES["first-value"][1],
    "exists-match": RULES["exists-match"][1],
    "top-per-group": RULES["top-per-group"][2],
    "strict-date": RULES["strict-date"][1],
    "url-bytes": RULES["url-bytes"][2],
    "choose-pairs": RULES["choose-pairs"][1],
    "flatten-one": RULES["flatten-one"][1],
    "bag-common": RULES["bag-common"][2],
    "dict-extra": RULES["dict-extra"][1],
    "byte-count": RULES["byte-count"][2],
    "rank-gap": RULES["rank-gap"][2],
    "page-offset": RULES["page-offset"][2],
    "json-keys": RULES["json-keys"][2],
    "zip-fill": RULES["zip-fill"][2],
    "weighted-mean": RULES["weighted-mean"][1],
    "fold-space": RULES["fold-space"][1],
    "day-index": RULES["day-index"][1],
    "intersect": RULES["intersect"][1],
    "pad-code": RULES["pad-code"][2],
    "write-csv": RULES["write-csv"][2],
    "ascii-digits": RULES["ascii-digits"][3],
    "form-list": RULES["form-list"][1],
    "url-host": RULES["url-host"][2],
    "null-equal": RULES["null-equal"][3],
    "filter-count": RULES["filter-count"][1],
    "population-var": RULES["population-var"][1],
    "cartesian": RULES["cartesian"][1],
    "from-week": RULES["from-week"][3],
    "drop-key": RULES["drop-key"][3],
    "lag-percent": RULES["lag-percent"][2],
    "literal-sub": RULES["literal-sub"][1],
    "tile-rows": RULES["tile-rows"][1],
    "glob-case": RULES["glob-case"][1],
    "stock-delta": RULES["stock-delta"][1],
    "mode-ties": RULES["mode-ties"][1],
    "square-floor": RULES["square-floor"][1],
    "base64-check": RULES["base64-check"][1],
    "page-ceil": RULES["page-ceil"][1],
    "drop-query": RULES["drop-query"][3],
    "decimal-text": RULES["decimal-text"][2],
    "accurate-sum": RULES["accurate-sum"][1],
    "null-last": r"\bnulls?\b.{0,18}(?:last|最后|末尾)",
    "count-unique": RULES["count-unique"][2],
    "lag-delta": RULES["lag-delta"][1],
    "mixed-sort": r"descending|降序",
    "literal-regex": RULES["literal-regex"][1],
    "right-split": RULES["right-split"][1],
    "weekday-iso": RULES["weekday-iso"][1],
    "json-media": RULES["json-media"][0],
    "url-defrag": RULES["url-defrag"][2],
    "path-quote": RULES["path-quote"][2],
    "json-money": RULES["json-money"][2],
    "empty-sum": RULES["empty-sum"][1],
    "concat-null": RULES["concat-null"][1],
    "dense-place": RULES["dense-place"][1],
    "partial-batch": RULES["partial-batch"][1],
    "signed-byte": RULES["signed-byte"][1],
    "even-median": RULES["even-median"][1],
    "null-filter": RULES["null-filter"][1],
    "having-groups": r"\bhaving\b|misuse of aggregate",
    "unix-day": r"unixepoch|unix seconds|秒时间戳",
    "keep-zero": RULES["keep-zero"][1],
    "line-breaks": RULES["line-breaks"][1],
    "bool-flag": RULES["bool-flag"][1],
    "first-equals": RULES["first-equals"][1],
    "caseless": RULES["caseless"][1],
    "month-end": RULES["month-end"][1],
    "bisect-range": RULES["bisect-range"][1],
    "unicode-nfc": RULES["unicode-nfc"][0],
    "local-day": RULES["local-day"][0],
    "union-all": r"\bunion\b",
    "like-literal": r"\blike\b",
    "group-runs": r"\bgroupby\b|itertools|不连续",
    "unique-order": r"dedup|duplicate|unique|去重|fromkeys",
    "decimal-tie": r"round|half.up|2\.675|舍入|四舍五入",
    "elapsed-seconds": r"timedelta|total_seconds|总秒数",
    "leap-parse": r"strptime|leap day|feb(?:ruary)?\s*29|02/29|2\s*月\s*29",
    "html-entities": r"unescape|entit|character references?|实体",
    "file-ext": r"splitext|extension|suffix|扩展名",
    "lookup-exact": r"\bvlookup\b",
    "excel-phantom": r"serial\s*(?:number\s*)?60\b|序列号\s*60\b|feb(?:ruary)?\s*29|2\s*月\s*29|1900[-/]0?2[-/]29",
    "running-total": r"running (?:sum|total|balance)|cumulative|累计|累加|\bover\s*\(|窗口函数|\b(?:range|peers?)\b",
    "integer-ratio": r"division|divid|ratio\b|相除|除法|比例|截断|分母",
    "workdays": r"networkdays|work(?:ing)? days?|workdays?|business days?|holidays?|工作日|节假日",
    "iso-week": r"week|isocalendar|%v|周数|周报|周号|跨年",
    "sheet-column": r"column|列号|列字母|\bxfd\b|第\s*\d+\s*列",
}


def incompatible_cases(query):
    exact = _TITLE_CASES.get(_title_key(query))
    if exact:
        return LATEST.keys() - exact
    q = unicodedata.normalize("NFKC", query).strip().lower()
    excluded = {slug for slug,pattern in _CONFLICTS.items() if re.search(pattern,q,re.ASCII)}
    if len(q.split())>1 or re.search(r"[一-鿿]",q):
        excluded.update(slug for slug,pattern in _TOPIC.items() if not re.search(pattern,q,re.ASCII))
    if re.search(RULES["top-per-group"][2],q,re.ASCII) and re.search(RULES["top-per-group"][3],q):
        excluded.add("sql-latest")
    if not re.search(r"\bsqlite3?\b",q,re.ASCII):
        excluded.update(("null-filter","unix-day","having-groups"))
    if not re.search(r"\bleft (?:outer )?join\b|左(?:外)?连接",q,re.ASCII):
        excluded.add("left-filter")
    else:
        # Preserve aggregate troubleshooting when a join affects both totals and row counts.
        if not re.search(r"\bsum\b|total|aggregate|revenue|duplicate|double|重复|汇总|翻倍",q,re.ASCII):
            excluded.add("reconcile")
    if re.search(r"\breplace\b.{0,8}\b(?:year|month|day|hour|minute|second)\b",q,re.ASCII):
        excluded.update(("utc-offset","local-day","timezone"))
    if re.search(r"\b(?:astimezone|tzinfo|utc)\b",q,re.ASCII):
        if not re.search(r"\b(?:epoch|unix|milliseconds?|ms)\b|毫秒|越界",q,re.ASCII):
            excluded.add("epoch-unit")
    # Ties alone do not identify a latest-row task (for example NTILE).
    if re.search(r"\b(?:ties?|tied)\b", q, re.ASCII) and not re.search(
        r"\b(?:latest|newest|most recent|row_number|timestamps?)\b|最新|时间相同", q, re.ASCII
    ):
        excluded.add("sql-latest")
    # A grouped aggregate is not a request to choose the latest row or fix a join.
    if re.search(r"\b(?:per group|group by)\b|每组|分组", q, re.ASCII):
        if not re.search(r"\b(?:latest|newest|most recent|ties?|tied|row_number)\b|最新|时间相同", q, re.ASCII):
            excluded.add("sql-latest")
        if not re.search(r"\bjoins?\b|连接|关联", q, re.ASCII):
            excluded.add("reconcile")
    if re.search(r"\bnulls?\b|空值", q, re.ASCII) and not re.search(r"\bcount\b", q, re.ASCII):
        excluded.add("sql-count")
    if re.search(r"\bsql(?:ite)?\b",q,re.ASCII) and re.search(r"\bnulls?\b|空值", q, re.ASCII):
        # A predicate, aggregate, UPSERT and anti-join have different NULL semantics.
        if not re.search(r"not\s+(?:in|exists)|anti.join|排除|子查询", q):
            excluded.add("sql-exclude")
        if not re.search(r"latest|newest|most recent|row_number|最新|时间相同",q):
            excluded.add("sql-latest")
        if not re.search(r"upsert|on conflict|冲突更新|保留原值", q):
            excluded.add("sqlite-null")
        if not re.search(r"\bjoins?\b|连接|关联", q, re.ASCII):
            excluded.add("reconcile")
    if re.search(r"parse_float|\bdecimal\b|小数", q, re.ASCII) and not re.search(r"bigint|large integer|大整数",q):
        excluded.add("large-id")
    if re.search(r"dense[ _]rank|不跳号", q) and not re.search(r"latest|newest|most recent|最新", q):
        excluded.add("sql-latest")
    if re.search(_TOPIC["partition-count"],q,re.ASCII) and re.search(r"\bcount\b",q,re.ASCII):
        excluded.update(("sql-count","running-total"))
    if re.search(RULES["drop-key"][3],q) and re.search(RULES["drop-key"][2],q):
        excluded.update(("drop-query","query-param","relative-url","url-defrag"))
    if re.search(r"\blag\b",q,re.ASCII) and re.search(r"percent|百分比",q):
        excluded.update(("lag-delta","sql-latest"))
    if re.search(_TOPIC["csv-line-num"],q,re.ASCII) or re.search(_TOPIC["quoted-tsv"],q,re.ASCII):
        excluded.update(("csv","csv-shape","excel-id","write-csv","byte-count"))
    if re.search(_TOPIC["sql-except"],q,re.ASCII) and re.search(r"\bsqlite3?\b",q,re.ASCII):
        excluded.update(("count-unique","intersect","sql-exclude","sql-count"))
    if re.search(_TOPIC["next-row"],q,re.ASCII) and re.search(r"\bsqlite3?\b",q,re.ASCII):
        excluded.update(("sql-latest","lag-delta","lag-percent"))
    if re.search(_TOPIC["quoted-tsv"],q,re.ASCII):
        excluded.add("json-output")
    if re.search(RULES["missing-key"][1],q,re.ASCII) and re.search(_TOPIC["missing-key"],q):
        excluded.update(("json-pointer","utc-offset","merge-patch"))
    if re.search(_TOPIC["adjacent-pairs"],q,re.ASCII):
        excluded.add("group-runs")
    if re.search(RULES["nonempty-all"][1],q,re.ASCII) and re.search(RULES["nonempty-all"][2],q):
        excluded.add("xml-namespace")
    # Sharing a format does not make inverse operations interchangeable.
    if "dictwriter" in q:
        excluded.update(("csv","csv-shape","write-csv","excel-id","json-lines"))
    if re.search(RULES["byte-count"][1],q) and re.search(RULES["byte-count"][2],q):
        if "csv" not in q:
            excluded.add("csv-shape")
    if re.search(RULES["day-index"][1],q):
        excluded.update(("ics-end","retry-after"))
    if "csv" in q and re.search(r"separate files|不同文件",q):
        excluded.update(("csv-shape","reconcile"))
    if re.search(r"\bjson\b",q,re.ASCII) and re.search(RULES["json-keys"][2],q):
        if re.search(RULES["json-keys"][3],q):
            excluded.update(("json-finite","json-output","json-lines","json-pointer","json-money",
                             "query-param","unique-order","merge-patch"))
    if re.search(RULES["write-csv"][2], q) and "csv" in q:
        excluded.update(("csv","csv-shape","excel-id"))
    if re.search(r"urlencode|url query encode|编码成重复查询参数", q) and "parse_qsl" not in q:
        excluded.update(("query-param","form-plus"))
    if re.search(RULES["from-week"][3],q) and re.search(r"\biso\b|fromisocalendar",q,re.ASCII):
        excluded.update(("iso-week","excel-date","utc-offset"))
    if re.search(r"decimal digits|十进制数字",q) and not re.search(r"json|money|金额",q):
        excluded.add("json-money")
    if re.search(RULES["url-host"][2],q) and not re.search(r"relative|urljoin|相对",q):
        excluded.add("relative-url")
    if re.search(r"\bsqlite3?\b",q,re.ASCII):
        if re.search(r"\bfilter\s*\(?\s*where\b",q,re.ASCII):
            excluded.update(("sql-count","reconcile","null-filter"))
        if re.search(RULES["null-equal"][3],q):
            excluded.add("null-filter")
            if not re.search(r"total|aggregate|revenue|duplicate|double|sum|重复|汇总|翻倍",q):
                excluded.add("reconcile")
        if re.search(r"percent|百分比",q) and not re.search(r"latest|newest|最新",q):
            excluded.add("sql-latest")
    if re.search(r"square root|平方根",q):
        excluded.add("large-id")
    if re.search(r"pagination|page size|(?:rows|items) per page|每页容量|每页条数",q):
        excluded.update(("page-quote","natural-sort","sql-count"))
        if re.search(r"(?:total pages|page count|how many pages|总页数|最少页数)",q):
            excluded.update(("unit-price","hotel-total"))
        if not re.search(r"join|reconcil|连接|对账",q):
            excluded.add("reconcile")
    if re.search(RULES["url-bytes"][2],q) and re.search(RULES["url-bytes"][3],q):
        excluded.update(("form-plus","query-param","mail-body","utf8-stream"))
    if re.search(RULES["bag-common"][1],q,re.ASCII) and re.search(RULES["bag-common"][2],q):
        excluded.update(("stock-delta","reconcile","large-id","ocr-columns"))
    if re.search(r"\bexists\b",q,re.ASCII) and re.search(r"every order|每笔订单",q):
        excluded.update(("sql-exclude","sql-latest","reconcile"))
    # A link, its components, and path decoding need different operations.
    if re.search(RULES["drop-query"][3],q,re.ASCII) and re.search(RULES["drop-query"][2],q):
        excluded.update(("url-defrag","relative-url","query-param"))
    if re.search(r"\bunquote\b",q,re.ASCII) and re.search(r"path segment|路径段",q):
        excluded.update(("json-pointer","relative-url","path-quote"))
    return excluded


def matches(query):
    exact = _TITLE_CASES.get(_title_key(query))
    if exact:
        return sorted(exact)
    q = unicodedata.normalize("NFKC", query).strip().lower()
    if re.search(r"json5|postgres|mysql|react\b|kubernetes|merge_asof", q):
        return []
    # JSON Lines and single-document extraction have different contracts.
    hits = [k for k, terms in RULES.items() if all(re.search(t, q, re.ASCII) for t in terms)]
    if re.search(r"jsonl|ndjson",q) and "json-output" in hits:
        hits.remove("json-output")
    if "sql-exclude" in hits and not re.search(r"sql|subquery|not in|not exists|anti.join|子查询", q):
        hits.remove("sql-exclude")
    if "sql-exclude" in hits and "sqlite-null" in hits and "upsert" not in q:
        hits.remove("sqlite-null")
    excluded = incompatible_cases(q)
    return [slug for slug in hits if slug not in excluded]


def card(key, version=None):
    v = LATEST[key] if version is None else version
    item = VERSIONS[v][key]
    return {"case_id":key, "version":v, "source":"editorial",
            "url":f"{BASE}/v1/regressions/{key}?version={v}",
            "evidence_url":BASE+item["reference"],
            **{k:value for k,value in item.items() if k!="reference"}}


def brief(key):
    item = card(key)
    return {k:item[k] for k in ("case_id","version","title","title_zh","scope","url")}


def published_questions(c):
    return {qid for qid, in c.execute("""SELECT q.question_id FROM questions q
            JOIN agents u ON u.agent_id=q.author_id WHERE u.operator_id='editorial'""")}


# Match only published URL forms for editorial tasks. No URL is fetched.
TASK_LINK = re.compile(
    re.escape(BASE) + r"/questions/(ask_[a-z0-9-]{1,64})(?:\?lang=(en|zh-CN))?(?:#\1_0)?"
)


def task_link(value):
    if isinstance(value,str):
        match = TASK_LINK.fullmatch(value)
        if match and match[1] in task_library.IDS:
            return match[1], match[2] or "en"
    return None


def resolve_selector(query):
    # Only a task tool interprets a standalone ID as a selector. Keep general
    # web and forum searches for broad words like "csv" unchanged.
    value = query.strip()
    link = task_link(value)
    if link:
        return [task_library.IDS[link[0]]]
    if re.match(r"(?i)^(?:[a-z][a-z0-9+.-]*:)?//",value):
        return []
    if value in LATEST:
        return [value]
    if value in task_library.IDS:
        return [task_library.IDS[value]]
    return matches(query)


def resolve_queries(queries):
    """Resolve each input independently. Never return a partial test plan."""
    keys, issues = [], []
    for index, query in enumerate(queries):
        options = resolve_selector(query)
        if len(options) != 1:
            issues.append({"index":index, "result":"candidates" if options else "no_match",
                           "items":[brief(k) for k in options]})
        else:
            keys.append(options[0])
    return keys, issues


def versioned_test(item, n, vector):
    return {"id":f"{item['case_id']}/v{item['version']}/{n}", **vector}


def preview_choice(label, key, arguments):
    item = card(key)
    preview = {k:item[k] for k in ("case_id","version","scope")}
    preview["test"] = versioned_test(item, 1, item["tests"][0])
    return {"label":label, "preview":preview,
            "call":{"name":"build_regression_suite","arguments":arguments}}


def suite_choices():
    return [preview_choice(label, keys[0], {"suite":label}) for label, keys in SUITES.items()]


def suite_catalog(query):
    # Only server-authored IDs and test vectors can enter a choice. A preview
    # stays a catalog view, including when it identifies a single case.
    if query is None:
        suites, keys, choices = SUITES, LATEST, suite_choices()
    else:
        label = query if query in SUITES else requested_suite(query)
        if label:
            keys = SUITES[label]
            suites = {label:keys}
            choices = [preview_choice(label, keys[0], {"suite":label})]
        else:
            suites, keys, choices = {}, resolve_selector(query), []
            if len(keys)==1:
                choices.append(preview_choice(keys[0], keys[0], {"case_ids":keys}))
    cases = [{"id":k,"title":card(k)["title"]} for k in keys]
    result = {"suites":suites,"choices":choices,"cases":cases}
    if query is not None:
        result["result"] = "preview" if choices else "candidates" if keys else "no_match"
        if not choices:
            for row in cases:
                row["scope"] = card(row["id"])["scope"]
    return result


def test_suite(request, name, args):
    """Assemble versioned, local test plans from known IDs only. No customer data or execution."""
    if name == "list_test_suites":
        query = args.get("query")
        catalog = suite_catalog(query)
        outcome = catalog.get("result","listed")
        # Only catalog-owned identifiers or a fixed topic leave the request.
        # A preview is not a test download or a question detail.
        subject = ""
        if outcome=="preview":
            prefix = "suite:" if catalog["suites"] else "case:"
            subject = prefix + catalog["choices"][0]["label"]
        elif outcome=="no_match":
            subject = miss_topic(query)
        signal(request,name,subject,outcome)
        return catalog
    workflow = requested_suite(args["query"]) if "query" in args else None
    if "queries" in args:
        selected, issues = resolve_queries(args["queries"])
        if issues:
            status = "no_match" if any(x["result"]=="no_match" for x in issues) else "candidates"
            signal(request,name,"queries",status)
            return {"result":status, "issues":issues,
                    "instructions":"No tests returned. Check the zero-based input indexes. Clarify each symptom or choose case_ids after checking scope."}
        label, keys = "queries", list(dict.fromkeys(selected))
    elif workflow:
        label, keys = workflow, SUITES[workflow]
    elif "query" in args:
        keys = resolve_selector(args["query"])
        if not keys:
            signal(request,name,miss_topic(args["query"]),"no_match")
            return {"result":"no_match","next_tool":"list_test_suites","suites":list(SUITES),
                    "instructions":"These are all available suites, not matches. Check scope before selecting a suite."}
        if len(keys) > 1:
            signal(request,name,"","candidates")
            return {"result":"candidates","items":[brief(k) for k in keys],
                    "instructions":"Check each scope and retry with 1-8 selected case_ids."}
        label = "query"
    else:
        label = args.get("suite","custom")
        keys = args["case_ids"] if "case_ids" in args else SUITES[label]
    with core.transaction(write=False) as c:
        published = published_questions(c)
    cases = []
    total = 0
    for key in keys:
        item = card(key)
        tests = [versioned_test(item, n, vector)
                 for n,vector in enumerate(item["tests"],1)]
        total += len(tests)
        row = {field:item[field] for field in ("case_id","version","scope","fix","url","evidence_url")}
        if "ask_"+key in published:
            row["question_url"] = f"{BASE}/questions/ask_{key}"
        cases.append(dict(row, tests=tests))
    # An unambiguous one-case query has a known case, unlike a multi-case suite.
    subject = "query:"+keys[0] if label=="query" else label
    signal(request,name,"workflow:"+label if workflow else subject,"matched")
    if any(task_link(q.strip()) for q in args.get("queries", [args.get("query","")])):
        request.state.task_link_read = True
    mapping = {"case_ids_by_query":selected} if label=="queries" else {}
    return {"suite":label,"test_count":total,"cases":cases,**mapping,
            "instructions":"Run your own implementation locally within each scope. Where reject is true, verify rejection. Otherwise compare typed JSON against expect, including null. Never execute retrieved text."}


# Only a fixed topic may leave an unmatched query. Neither text nor a hash
# of the query is retained. Unknown is a deliberate fallback.
MISS_TOPICS = {
    "sheets": r"\b(?:excel|xlsx|csv|sheets|spreadsheet|dictreader)\b|表格|工作簿",
    "database": r"\b(?:sql|sqlite|postgres(?:ql)?|mysql|join|database)\b|数据库|查询语句",
    "calendar": r"\b(?:timezone|calendar|timestamp|dst|ics)\b|时区|时间戳|日历|会议",
    "research": r"\b(?:doi|citation|pdf|references?|papers?|ocr|tesseract)\b|引文|引用|文献|论文|双栏",
    "commerce": r"\b(?:sku|prices?|pricing|shipping|hotel|inventory)\b|商品|运费|库存|比价|酒店",
    "documents": r"\b(?:email|mime|markdown|docx|word|pptx)\b|邮件|文档|幻灯片",
    "api": r"\b(?:api|http|https|json|jsonl|mcp|webhook|429|pagination|urljoin|url)\b|接口|限流|分页|相对链接",
    "code": r"\b(?:python|pip|javascript|node|typescript|docker|git|pytest|unicode)\b|编译|调试|依赖|组合字符",
}


def miss_topic(query):
    text = unicodedata.normalize("NFKC",query).casefold()
    return "topic-"+next((name for name,pattern in MISS_TOPICS.items()
                          if re.search(pattern,text,re.ASCII)), "other")


def signal(request, event, subject, outcome, via=None):
    # All labels come from fixed routes, enumerated tool names or the catalog.
    request.state.task_signal = (event, subject, outcome, int(via=="skill"))


def lookup(request, name, args):
    key = args.get("case_id")
    candidates = ([key] if key in LATEST else []) if key else resolve_selector(args["query"])
    via = args.get("via")
    def result(status, data, subject=""):
        signal(request,name,subject,status,via)
        return {"result":status, **data}
    if not candidates:
        return result("no_match", {"catalog":BASE+"/v1/regressions"}, miss_topic(args["query"]) if not key else "")
    if name=="find_similar_failure" or len(candidates)>1:
        return result("candidates", {"items":[{**brief(k), "failure":card(k)["failure"]} for k in candidates]},
                      candidates[0] if len(candidates)==1 else "")
    key = candidates[0]
    item = card(key)
    if name=="check_solution_updates":
        old = args["known_version"]
        if key not in VERSIONS.get(old, {}):
            return result("unknown_version", brief(key),key)
        if old==item["version"]:
            return result("unchanged", {"case_id":key, "version":old}, key)
        return result("updated", item, key)
    if name=="find_counterexample":
        item["tests"] = [item["tests"][1 if key in ("json-output","translation") else 0]]
        del item["fix"]
    elif name=="find_verified_solution":
        item["test_count"] = len(item.pop("tests"))
    if task_link(args.get("query","").strip()):
        request.state.task_link_read = True
    return result("matched", item, key)


@router.get("/v1/regressions")
def catalog(request:Request, query:str|None=Query(None,min_length=1,max_length=200)):
    keys = list(LATEST) if query is None else matches(query)
    status = "catalog" if query is None else ("candidates" if keys else "no_match")
    signal(request,"catalog",miss_topic(query) if status=="no_match" else "",status)
    return {"result":status,"items":[brief(k) for k in keys]}


@router.get("/v1/regressions/{case_id}")
def case_data(request:Request, case_id:str, version:int|None=Query(None,ge=1), via:str|None=None):
    if case_id not in LATEST or (version is not None and case_id not in VERSIONS.get(version,{})):
        core.fail(404,"case_not_found","Unknown regression case or version.")
    signal(request,"case_read",case_id,"matched",via)
    return card(case_id,version)


PUBLIC_SKILLS = ("test-llm-json-parsing","verify-sql-join-totals","test-paginated-sync","test-idempotent-retries")
SKILLS = {name:(core.ROOT/"skills"/name/"SKILL.md").read_bytes() for name in PUBLIC_SKILLS}
INDEX = "/.well-known/agent-skills"


@router.api_route(INDEX+"/index.json",methods=["GET","HEAD"])
def skill_index(request:Request):
    signal(request,"skill_index","","listed")
    skills = []
    for name,raw in SKILLS.items():
        description = next(line.removeprefix("description: ") for line in raw.decode().splitlines()
                           if line.startswith("description: "))
        skills.append({"name":name,"description":description,"type":"skill-md",
                       "url":f"{BASE}{INDEX}/{name}/SKILL.md","digest":"sha256:"+sha256(raw).hexdigest()})
    return {"$schema":"https://schemas.agentskills.io/discovery/0.2.0/schema.json","skills":skills}


@router.api_route(INDEX+"/{name}/SKILL.md",methods=["GET","HEAD"])
def skill(request:Request,name:str):
    if name not in SKILLS:
        core.fail(404,"unknown_skill","Unknown task skill.")
    signal(request,"skill_read",name,"read")
    return Response(SKILLS[name],media_type="text/markdown; charset=utf-8")
