"""Parse battle templates and estimate speed independently of the QQ transport."""

# 辅助函数 - 解析测速数据
def parse_speed_data(text: str):
    """
    解析用户输入的测速数据
    返回格式: (allies, enemies) 或错误信息
    """
    lines = [line.strip() for line in text.split('\n') if line.strip()]

    if len(lines) < 4:
        return None, "❌ 输入数据不完整，请检查格式"

    allies = []
    enemies = []
    current_section = None

    for line in lines:
        # 检测部分切换
        if line in ["我方", "我方角色", "我方成员"]:
            current_section = "ally"
            continue
        if line in ["敌方", "敌方角色", "敌人"]:
            current_section = "enemy"
            continue

        # 解析数据行
        parts = line.split()

        if current_section == "ally":
            if len(parts) < 4:
                return None, f"❌ 我方数据格式错误: {line}"

            try:
                ally_data = {
                    'name': parts[0],
                    'init': float(parts[1]),
                    'current': float(parts[2]),
                    'speed': int(parts[3]) if parts[3] != '0' else None
                }
                allies.append(ally_data)
            except ValueError:
                return None, f"❌ 数值格式错误: {line}"

        elif current_section == "enemy":
            if len(parts) < 3:
                return None, f"❌ 敌方数据格式错误: {line}"

            try:
                enemy_data = {
                    'name': parts[0],
                    'init': float(parts[1]),
                    'current': float(parts[2])
                }
                enemies.append(enemy_data)
            except ValueError:
                return None, f"❌ 数值格式错误: {line}"

    # 验证数据
    if not allies:
        return None, "❌ 未输入我方角色数据"
    if not enemies:
        return None, "❌ 未输入敌方角色数据"

    # 检查至少一个我方角色有速度
    if all(ally['speed'] is None for ally in allies):
        return None, "❌ 至少需要一名我方角色提供速度值"

    return (allies, enemies), None


# 辅助函数 - 计算测速结果
def compute_speed_results(allies, enemies):
    """执行测速计算逻辑"""
    results = []
    warning = False

    # 预处理我方数据
    valid_allies = [a for a in allies if a['current'] > a['init']]

    if not valid_allies:
        return None, "⚠️ 我方角色行动值未增加，请检查输入", False

    # 对每个敌方角色计算速度
    for enemy in enemies:
        enemy_diff = enemy['current'] - enemy['init']
        if enemy_diff <= 0:
            continue  # 跳过行动值未增加的敌方

        speeds = []
        for ally in valid_allies:
            ally_diff = ally['current'] - ally['init']
            if ally_diff <= 0:
                continue

            if ally['speed']:  # 如果提供了速度
                speed = (enemy_diff / ally_diff) * ally['speed']
                speeds.append(speed)

        if speeds: # 至少提供了一个我方速度
            avg_speed = sum(speeds) / len(speeds)
            max_speed = max(speeds)
            results.append({
                '敌方名称': enemy['name'],
                '估算速度(平均)': round(avg_speed, 2),
                '最大速度': round(max_speed, 2),
                '参考角色数': len(speeds)
            })
            if abs(avg_speed - max_speed) > 5:
                warning = True

    return results, None, warning


def compute_prob(smaller: int, bigger: int) -> str:
    """低速方先动的概率。双方独立均匀起跑，剩余进度范围为 95%～100%。"""
    # 用整数判断临界点，等价于 P = (20 - 19r)² / (2r)，r 为快慢速度比。
    margin = 20 * smaller - 19 * bigger
    if margin <= 0:
        return "0%"
    percent = 50 * margin ** 2 / (smaller * bigger)
    if percent < 0.01:
        return "<0.01%"
    return f"{percent:.2f}".rstrip("0").rstrip(".") + "%"
