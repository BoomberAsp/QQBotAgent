"""Presentation of Host-authorized group statistics. The worker never opens group storage."""

PAGE_SIZE = 8
FIELDS = {"balance": "群币余额", "earned": "累计群币", "exp": "好感经验",
          "level": "好感等级", "judge": "淫乱度"}
SCORES = {"余额": "群币余额", "累计": "累计群币", "好感": "好感经验",
          "收藏": "收藏积分", "好运": "好运分", "淫乱": "淫乱度"}


async def execute(name, args):
    data = {"范围": "本群已公开指标"}
    if args["period"]:
        data["周期"] = args["period"]
    if name == "group_growth_stats":
        data["昵称"] = args["nickname"]
        data.update({FIELDS[key]: value for key, value in args["values"].items()})
        return data
    if name != "group_growth_leaderboard":
        raise ValueError("Unexpected growth query")
    page = args["page"]
    label = SCORES[args["category"]]
    data.update({"范围": "仅在本群智能体可见的成员中排名", "榜单": label, "页码": page,
                 "有下一页": args["more"], "榜单成员": [
                     {"名次": i, "昵称": row["nickname"], label: row["score"]}
                     for i, row in enumerate(args["entries"], (page - 1) * PAGE_SIZE + 1)]})
    return data
