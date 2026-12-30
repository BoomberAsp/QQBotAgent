"""Release guidance shared by Lucima technical support and direct group replies."""
import re

RELEASES = "https://github.com/StardustChocolate/lucima-tools/releases"
CHECK = "已安装的话，请在璐茜玛「关于我们 → 检查更新」查看当前平台和更新渠道提供的版本。"
# A confirmed test series does not establish who maintains each individual build.
TEST_BASES = frozenset({"1.3.4"})
THIRD_PARTY = frozenset({"1.3.4.77"})
RELEASE_RULE = (
    "璐茜玛 GitHub Releases 只证明该页列出的下载包，源码、标签和更新日志只证明相应版本有记录。"
    "两者都不能证明用户渠道的最新版，也不能因缺包否认某版本存在。查下载或最新版优先用 lucima_diagnose。"
    "引导已安装用户在「关于我们 → 检查更新」核对，不能据此建议升降级。"
    f"保留四段版本全号。{'、'.join(v + '.xx' for v in sorted(TEST_BASES))} 都是测试版。"
    f"{'、'.join(sorted(THIRD_PARTY))} 是第三方开发的测试版，不由我们维护。"
    "其他四段号也可能是测试版，须核实来源，不推断为官方构建号或套用正式版修复。"
)

PRODUCT = re.compile(r"lucima(?:\s*tools)?|璐茜玛|璐西玛|露西玛|露茜玛", re.I)
FOUR = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,4}\.\d{1,4}\.(?:\d{1,4}|xx?))(?!\d|\.\d)", re.I)
# Only exclude the associated number. A report may also name the OS or server.
OTHER_VERSION = re.compile(
    r"(?:(?:游戏|系统|IP|服务器|主机|代理|连接|访问|地址)"
    r"(?:版本号?|地址)?[\s:：是为v]*|https?://\S*)$", re.I)
DOWNLOAD = re.compile(
    r"(?:在哪|哪里|哪儿|去哪).{0,4}下|怎么下载|求.{0,6}下载|下载.{0,5}(?:链接|地址|入口|页面|渠道|在哪|哪里)"
    r"|安装包.{0,5}(?:哪|链接|地址)|最新版.{0,10}下载|(?:官方|电脑|PC|安卓|Windows)版下载", re.I)
CURRENT = re.compile(
    r"最新(?:的)?(?:版|稳定版|正式版|更新)|版本.{0,5}最新|现在.{0,6}(?:什么版|哪个版|几版|版本号)"
    r"|当前.{0,3}版本号|更新到.{0,4}(?:多少|哪|几)")
OTHER_TASK = re.compile(
    r"机器人版|QQ[版端]|增强版|魔改版|失败|报错|异常|闪退|超时|卡住|无法|错误|不动|怎么用|打不开"
    r"|更新了什么|更新内容|更新日志|改动|变化|区别|对比|比较|支持|功能|同时|顺便|帮我.{0,5}(?:领|刷|查账号)", re.I)
# For a direct reply accept only a short version/download question, with no
# unrecognised subject, other product name, or additional task.
FOLLOWUP_WORDS = re.compile(
    r"windows|pc|android|ios|github|releases?|工具|软件|客户端|电脑|手机|安卓|苹果|端|"
    r"请问|求|一下|可是|但是|刚才|之前|到底|目前|现在|当前|那|你|我|还|说|用|的|是不是|是|不|就|已经|有|"
    r"版本号|最新|正式|测试|稳定|官方|版|本|号|更新|到|了|下载|安装包|地址|链接|页面|渠道|入口|"
    r"什么|多少|为什么|为啥|怎么|哪|里|儿|个|几|在|去|吗|呢|呀|啊|吧|么|"
    r"v?\d+(?:\.\d+){1,3}(?:\.xx?)?|[\s，,。.!！?？:：~～]", re.I)


def four_part(question, *fields):
    """A shortened argument must never override the full version in the question."""
    matches = [v.lower().removeprefix("v") for v in fields if v and FOUR.fullmatch(v.lstrip("vV"))]
    for match in FOUR.finditer(question):
        before = question[:match.start()]
        if OTHER_VERSION.search(before) or re.match(r":\d", question[match.end():]):
            continue
        # Unlabelled four-part strings are often IP addresses. Only infer the 1.x family.
        value = match[1].lower()
        if value.startswith("1.") or re.search(r"(?:版本号?|[vV])[\s是为:：]*$", before):
            matches.append(value)
    return next((v for v in matches if v in THIRD_PARTY), matches[0] if matches else "")


def build_guidance(version):
    base = version.rsplit(".", 1)[0]
    if version in THIRD_PARTY:
        return (f"璐茜玛 {version} 是第三方基于 {base} 开发的测试版，不由我们维护。"
                "不能用第四段判断它比正式版新，或认定它包含哪些官方修复。更新和故障请向测试包的开发者确认。")
    if base in TEST_BASES:
        return (f"璐茜玛 {version} 属于 {base} 系列测试版。测试包可能有独立改动，"
                "不能直接套用正式版的修复记录。请向提供安装包的人确认具体改动和更新方式。")
    return (f"璐茜玛 {version} 是未核实的四段版本号，可能是测试版。"
            f"不能仅凭前三段就认定它等同于官方 {base}，也无法确认维护方。请核对关于页和安装包来源。")


def distribution_question(question):
    if OTHER_TASK.search(question):
        return False
    if DOWNLOAD.search(question):
        return True
    # A question specifically about the contents of GitHub needs a live lookup.
    if re.search(r"github|release", question, re.I):
        if re.search(r"(?:为什么|为啥|怎么).{0,18}没有.{0,4}v?\d+\.\d+\.\d+", question, re.I):
            return True
        if not re.search("你.{0,4}说|全渠道|是不是|为啥|为什么|怎么", question):
            return False
    return bool(CURRENT.search(question) and (
        re.search(r"多少|哪|谁|几|什么|版本号|更新到|你.{0,5}说|是|确认|到底|现在|当前", question)
        or question.rstrip("呢啊吗呀？? 。").endswith(("最新版", "最新版本"))))


def distribution_answer(question):
    if DOWNLOAD.search(question):
        return ("可以在璐茜玛官方 GitHub Releases 页面查找公开安装包，按设备选择对应文件。\n"
                f"{RELEASES}\n这里可能没有最新包。{CHECK}")
    return ("GitHub Releases 只列出在该页发布的包，更新可能滞后。"
            "源码中出现更高的版本号也不代表已提供下载。我无法据此确认你能安装的最新版。" + CHECK)


def group_release_reply(question, previous_answer):
    """Use only this speaker's recent answer to disambiguate a short follow-up."""
    if len(question) > 100 or OTHER_TASK.search(question):
        return None
    version = four_part(question)
    if not version and not distribution_question(question):
        return None
    if FOLLOWUP_WORDS.sub("", PRODUCT.sub("", question)):
        return None
    prefix = ""
    if not PRODUCT.search(question):
        prior = previous_answer()
        if not PRODUCT.search(prior):
            if not ("竞技场" in prior and "巡检" in prior):
                return None
            prefix = "如果你问的是璐茜玛，"
    return prefix + (build_guidance(version) if version else distribution_answer(question))
