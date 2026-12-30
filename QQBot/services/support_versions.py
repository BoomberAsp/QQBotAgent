"""Resolve deployment, edition and release before looking up any client-specific answer."""
import re

from .lucima_distribution import build_guidance, four_part

ASK = "请确认关于页版本号、平台及下载渠道，截图请遮住个人信息。"
GEAR = re.compile(r"装备推荐|推荐装备|适配角色|装备匹配")
ENTRY = re.compile(r"没有|没找到|没看到|找不着|缺失|有无|为啥没|怎么没|找不到|看不到|不见|不显示|缺少|在哪|哪里|哪版|哪一版|入口|按钮|支持|有没有|新增|何时|什么时候|版本|哪儿|能否|可以.{0,8}吗|怎么开|如何开")
FAULT = re.compile(r"报错|异常|失败|闪退|错误|打不开|卡住|无响应|点不了|没反应|无法|崩溃|不生效|不工作")
VERSION = re.compile(r"(?<![\d.])(\d{1,3}\.\d{1,4}\.\d{1,4})(?![\d.])")


def number(v):
    return tuple(map(int, v.split(".")))


def resolve(args, manifest):
    q = args["question"]
    platform = args.get("platform", "unknown")
    edition = args.get("edition", "unknown")
    ver = args.get("version", "").lower().lstrip("v")
    source = args.get("version_source", "unknown")
    build = args.get("build_id", "").lower()
    compare = args.get("compare_version", "").lower().lstrip("v")
    # Never truncate a test build to a supported release, even if the model
    # supplied only its first three components or a conflicting build_id.
    full = four_part(q, ver, compare)
    if full:
        return None, build_guidance(full)
    if not re.search(r"游戏版本|系统版本|iOS\s*\d|安卓\s*\d", q, re.I):
        matches = list(dict.fromkeys(VERSION.findall(q)))
        if len(matches) == 1 and not ver and not compare:
            ver = matches[0]
            source = "inferred"
        if len(matches) == 2 and not compare and re.search("比较|区别|差别|对比|差异|相比|升级|更新|改动", q):
            if not ver:
                ver = matches[-1]
                source = "inferred"
            if ver in matches:
                compare = next(v for v in matches if v != ver)
    if edition == "unknown":
        detected = [e for e, pattern in (("bot", r"机器人版|QQ端|QQ版"), ("official", "官方版|原版"),
                                         ("enhanced", "增强版|魔改版")) if re.search(pattern, q, re.I)]
        if len(detected) == 1:
            edition = detected[0]
    if platform == "unknown" and edition == "bot":
        platform = "qq"
    if platform == "unknown" and re.search("苹果|iOS|iPhone", q, re.I):
        platform = "ios"
    if ((platform == "qq" and edition not in ("unknown", "bot"))
            or (edition == "bot" and platform != "qq")):
        return None, "客户端和机器人端版本信息冲突。" + ASK
    if platform == "qq":
        edition = "bot"
    route = dict(version=ver, edition=edition, platform=platform, source=source)
    if compare and (edition in ("bot", "enhanced") or not (ver or build)):
        return None, "指定两个版本对比时需明确官方主版本及参照版本。机器人或增强版请单独说明渠道。"
    if not manifest:
        if platform == "qq" and not build:
            return dict(route, match="deployed", primary="bot", compare=None), ""
        return None, "客户端版本索引暂不可用。" + ASK
    current, latest = manifest["base"], manifest["latest"]
    official = manifest["official"]
    route.update(generation=manifest["generation"], highest_indexed_source=latest, deployed=current["version"])
    if build:
        by_hash = [e for e in [current, *official.values()] if e["commit"].startswith(build)]
        if len(by_hash) != 1:
            return None, "没有匹配该构建号的源码，暂时不能确认本机行为。" + ASK
        hit = by_hash[0]
        if (ver and ver != hit["version"] or edition not in ("unknown", hit["edition"])
                and not (edition == "bot" and hit is current)):
            return None, "构建号与版本或发行渠道不一致。" + ASK
        ver = hit["version"]
        edition = hit["edition"] if edition != "bot" else edition
        route.update(version=ver, edition=edition, source="build")
    if compare and (compare not in official or ver not in official or compare == ver or edition == "enhanced"):
        return None, "请提供两个不同且已收录的官方版本号。"
    if edition == "bot":
        return dict(route, primary="bot", compare=None, match="deployed"), ""
    if platform == "ios" and edition == "enhanced" and not current["ios"]:
        return None, "未收录该增强版的 iOS 实现。官方从 1.4.0 开始提供 iOS 客户端。" + ASK
    if edition == "enhanced" and ver and ver != current["version"]:
        return None, f"增强版仅收录 {current['version']} 的参考源码，无法核实 {ver}。请提供构建号或下载渠道。"
    if ver and ver not in official and ver != current["version"]:
        return None, (f"源码索引未收录完整版本 {ver}。目前收录到 {latest}，这只说明源码覆盖范围，"
                      "不能断定该版本不存在，也无法据此推荐升级或降级。" + ASK)
    if edition == "official" and ver and ver not in official:
        return None, "没有对应的官方源码。" + ASK
    if platform == "ios" and ver and not official.get(ver, {}).get("ios"):
        return None, "官方从 1.4.0 才提供 iOS 客户端。请核对是否把系统或游戏版本当成了工具版本。"
    if compare:
        if platform == "ios" and not official[compare]["ios"]:
            return None, "官方 iOS 客户端从 1.4.0 起提供，无法对比此前的 iOS 实现。"
        route["explicit_compare"] = True
        return dict(route, primary="official-" + ver, compare="official-" + compare,
                    match="version" if edition == "official" else "reference"), ""
    if edition == "enhanced" or ver and ver not in official:
        main, other = "enhanced", "official-" + current["version"] if current["version"] in official else None
    else:
        main = "official-" + (ver or latest)
        other = None
        if edition == "unknown" and ver == current["version"] and platform != "ios":
            main, other = "official-" + ver, "enhanced"
        elif not ver and edition == "unknown" and platform != "ios":
            other = "enhanced"
        elif ver and ver != latest:
            other = "official-" + latest
        elif ver and ver == latest and len(official) > 1 and platform != "ios":
            other = "official-" + sorted(official, key=number)[-2]
    if not ver:
        match = "unspecified"
    elif edition == "unknown" and ver == current["version"] and platform != "ios":
        match = "ambiguous"
    elif edition == "unknown" or source == "inferred":
        match = "reference"
    elif build:
        match = "build"
    else:
        match = "version"
    return dict(route, primary=main, compare=other, match=match), ""


def scope(route):
    msg = {
        "ambiguous": "同版本有官方和增强两种实现，分别说明差异并确认下载渠道。",
        "unspecified": "用户未确认版本，只能给条件式建议。功能缺失或界面不一致时请核对关于页。",
        "reference": "版本或发行渠道尚未核实，请标注参考范围，不要据此断定安装包行为。",
        "version": "按版本和渠道匹配，实际构建可能不同。",
        "build": "已匹配指定构建。",
        "deployed": "仅依据服务器正在运行的机器人桥接版本，客户端版本不适用。",
    }[route["match"]]
    return msg + "源码索引与 GitHub Releases 均不能证明用户渠道的最新版。未读取用户日志或账号，只转述可能原因和安全步骤，不展示内部路径。"


def lookup(q, route, manifest):
    if not manifest or route["edition"] == "bot" or route.get("explicit_compare"):
        return None
    ver, edition = route["version"], route["edition"]
    base = manifest["base"]
    if route["platform"] == "web":
        return None  # browser trial can suppress native controls
    if GEAR.search(q) and ENTRY.search(q) and not FAULT.search(q) and not re.search("词条|短码|评分|适合谁", q):
        official = manifest["official"]
        if base["gear"] and not any(v["gear"] for v in official.values()):
            answer = (f"已核对的官方版本（{min(official, key=number)} 到 {manifest['latest']}）没有工具箱的装备推荐入口。"
                      f"增强版 {base['version']} 的参考构建包含该功能。背包的装备页与角色适配是两个功能。")
            if edition == "enhanced":
                answer += "请核对工具箱入口和实际构建号。"
            elif edition == "unknown":
                answer += "请确认安装包的下载渠道。"
            return dict(id="gear-edition", answer=answer, reference="frontend/index.html",
                        editions={"enhanced": base["version"], "official": list(official)})
    found = [f for f in manifest["features"] if re.search(f["pattern"], q, re.I)]
    if len(found) != 1:
        return None
    f = found[0]
    first, name = f["version"], f["label"]
    if f["kind"] == "fixed":
        if edition == "enhanced" or (ver and number(ver) >= number(first)):
            return None
        answer = f"官方 {first} 更新记录提到修复了{name}的问题。现象相似，不能据此确认原因。请核对版本和渠道。"
    else:
        before = ver and number(ver) < number(first)
        if not ENTRY.search(q) or (FAULT.search(q) and not before):
            return None
        if edition == "enhanced":
            return None
        answer = f"官方从 {first} 起支持{name}。" + f.get("note", "")
        if before:
            answer += f"如果用的是官方 {ver}，该版本尚无此功能。"
        elif not ver or edition == "unknown":
            answer += "请核对关于页版本和发行渠道。"
        elif ver:
            return None  # feature exists, investigate the real failure or location
    return dict(id=f["id"], answer=answer, reference=f"official-{manifest['latest']}/CHANGELOG.md:{f['line']}",
                **{f["kind"] + "_in": first})
