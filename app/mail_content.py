"""离线邮件草稿与规则预评；不处理审批、存储或投递。"""
import re

from . import ai


# 业务线索、模拟输入、交接动作、英文摘要。仅演示流程，不声称已有客户或成效。
_CLEANING = r"保洁|家政|\bcleaning\b"
_CASES = (
    (r"正畸|矫正|orthodont|invisalign", "首次咨询矫正，希望周三放学后到诊", "前台核对正畸初诊档期", "first orthodontic visit, Wednesday after school; check availability"),
    (r"牙科|牙医|齿科|\bdent(?:al|ists?|istry)\b", "想周五上午洗牙，未说明是否初诊", "牙科前台确认初诊或复诊", "Friday morning dental cleaning; confirm whether this is a first visit"),
    (_CLEANING, "周五上午需要清洁两居室，厨房需深度清洁", "保洁主管核对工作范围和上门时间", "two-bedroom home cleaning on Friday morning; confirm kitchen deep clean and arrival time"),
    (r"咖啡豆批发|wholesale coffee|coffee wholesale", "每月需要二十公斤拼配豆，下月首周交货", "销售核对豆种、库存和报价", "20 kg of blended coffee monthly, starting next month; check stock and pricing"),
    (r"早午餐|brunch", "周日四人早午餐，需要儿童椅", "店员核对座位和儿童椅余量", "Sunday brunch for four; check seating and a high chair"),
    (r"烘焙|面包|bakery", "周六九点取十二个可颂", "烘焙师核对出炉时间和数量", "12 croissants for Saturday at nine; check the baking schedule"),
    (r"咖啡豆|手冲|roast", "想找适合手冲的低酸咖啡豆", "咖啡师核对在售豆单和研磨需求", "low-acidity beans for pour-over; check stock and grind preference"),
    (r"咖啡|coffee|caf[eé]|oat latte", "周一早上想取六杯燕麦拿铁", "咖啡师核对燕麦奶库存和取餐时间", "six oat lattes on Monday morning; confirm oat milk and pickup time"),
    (r"餐饮|餐厅|restaurant|vegetarian dinner", "周五晚餐两人，想看素食菜单", "店员核对当日菜品和座位", "vegetarian dinner for two on Friday; check menu and seating"),
    (r"漏水检测|leak detection", "公寓厨房天花板昨夜开始渗水", "调度员核对渗水位置和检测时段", "apartment kitchen ceiling leak since last night; confirm inspection time"),
    (r"抢修|紧急管道|emergency plumb", "地下室水管突然破裂，仍在漏水", "值班人员立即跟进紧急报修", "active pipe burst in basement; alert the on-call dispatcher immediately"),
    (r"热水器|water heater", "北区住宅的电热水器不出热水", "维修人员核对型号和服务范围", "electric water heater, no hot water; confirm model and service area"),
    (r"管道|plumb|drain", "厨房水槽堵塞，希望下午上门", "调度员核对服务区域和疏通档期", "blocked kitchen sink; check service area and afternoon plumbing slots"),
    (r"酒店|订房|hotel", "两人周六入住一晚，想订双床房", "前台核对房态和入住时间", "two guests on Saturday for one night; check twin rooms"),
    (r"美业|美发|美容|salon", "周五下班后想预约护理", "店员确认护理项目和可用时段", "Friday evening salon visit; confirm treatment and availability"),
    (r"体验课|健身|gym|yoga", "新会员想试周六上午的团课", "教练核对课程级别和余位", "Saturday morning trial class; check level and capacity"),
    (r"法律|律师|\blaw(?:yers?)?\b", "租约咨询，希望周二回电", "律所前台核对业务范围并安排回电", "lease inquiry; check practice area and Tuesday callback window"),
    (r"房产|看房|real estate", "想周日看市中心两居室", "经纪人核对预算和看房档期", "downtown two-bedroom viewing on Sunday; confirm budget and access"),
    (r"车辆|汽修|mechanic", "轿车刹车异响，希望周一送修", "维修顾问核对车型和接车时间", "sedan with noisy brakes; confirm model and Monday drop-off"),
    (r"零售|商品|store", "想订三件蓝色款，周末取货", "店员核对规格和库存", "three units in blue for weekend pickup; check variant and stock"),
)
_DEFAULT = ("周五前需要报价，尚未提供规格", "员工核对需求和报价期限", "quote needed by Friday; confirm specifications and deadline")
_INVITE = re.compile(
    r"\b(?:(?:would|could|can|shall) (?:you|we|i|your team|a|an)|are you|do you|"
    r"open to|interested in|let['’]s|please|happy to|how about|^(?:book|schedule))"
    r"\b(?![^.!?\n]{0,120}\bfor (?:a |the |your )?(?:customers?|clients?)\b)"
    r"[^.!?\n]{0,120}\b(?:demo|demonstration|call|chat|meeting|meet|minutes?|walkthrough|walk through|show you|discuss|connect)\b", re.I | re.M
)
_CLAIM = re.compile(r"\d\s*[%％]|保证业绩|成功案例|真实案例|翻倍|\b(?:guaranteed|doubled|tripled|we helped|we achieved)\b", re.I)
_SAMPLE = re.compile(r"\b(?:hypothetical|simulated|illustrative|mock|fictional) (?:example|scenario|inquiry|note|case)\b", re.I)
_CTA = "Would you be open to a 15-minute demo using a sample inquiry?"
_HOOK_MARK = "/api/hook/"
_CLOSING = re.compile(r"(?im)^(?:best(?: regards)?|warm regards|regards|thanks|many thanks|sincerely|cheers)[,! ]*$")


def hook_line(hook_url: str) -> str:
    """邮件结尾的意向钩子句；点击链接或文字即表示对方有意向交谈。"""
    return f"If you'd like to talk, click here to let us know: {hook_url}"


def _with_hook(body: str, hook_url: str = "") -> str:
    """在正文末尾的祝福语/署名之前插入钩子；已含钩子时不重复插入。"""
    url = (hook_url or "").strip()
    if not url or url in body or _HOOK_MARK in body:
        return body
    line = hook_line(url)
    closing = _CLOSING.search(body)
    if closing:
        head = body[:closing.start()].rstrip()
        tail = body[closing.start():].lstrip()
        return "\n\n".join(part for part in (head, line, tail) if part)
    return f"{body.rstrip()}\n\n{line}" if body.strip() else line


def _case(place):
    # 类目优先。仅在同类中允许本地分析细化宽泛的咖啡店、管道工类目。
    category = place.get("category") or ""
    scene = ai.outreach_for(place, None)["solution"].split("试点 AI ")[-1].partition("助手")[0]
    if ((re.search(r"\bcoffee shop\b", category, re.I) and scene.startswith("咖啡豆"))
            or (category.strip().lower() == "plumber" and scene.startswith(("管道", "热水器", "漏水")))):
        category = scene
    for text in (category, scene, place.get("name") or "", place.get("industry") or ""):
        for pattern, inquiry, action, note in _CASES:
            if re.search(pattern, text, re.I):
                return inquiry, action, note, pattern
    return *_DEFAULT, ""


def _insert(body, text):
    """Place new material before an invitation or sign-off, retaining custom text."""
    invite = _INVITE.search(body)
    closing = re.search(r"(?im)^(?:best(?: regards)?|regards|thanks|sincerely|cheers)[,! ]*$", body)
    pos = min((m.start() for m in (invite, closing) if m), default=len(body))
    if pos < len(body):
        pos = max(body.rfind(mark, 0, pos) for mark in ("\n", ".", "!", "?")) + 1
    return "\n\n".join(s for s in (body[:pos].rstrip(), text, body[pos:].lstrip()) if s)


def _with_sample(body, note):
    if _SAMPLE.search(body):
        return body
    return _insert(body, f"Hypothetical example: AI could draft this note for review: “{note}.”")


def generate(place: dict, hook_url: str = "") -> dict:
    extra = place.get("extra") or {}
    draft = ai.outreach_for(place, extra.get("outreach"))
    if _CLAIM.search(" ".join(draft.values())):
        draft = ai.outreach_for(place, None)
    inquiry, action, note, pattern = _case(place)
    if pattern == _CLEANING and not re.search(r"保洁|清洁|家政", draft["solution"]):
        # 原有本地场景没有保洁，不能根据店名把诊所保洁商当成牙科诊所。
        greeting = ai.outreach_for(place, None)["body"].split("\n", 1)[0]
        draft = ai.outreach_for(place, {
            "source": ai.ANALYZED_HEURISTIC,
            "solution": "试点从脱敏保洁咨询中提取房间数、清洁范围和上门时段，生成工单，由员工核对后回复，记录处理时间和漏项。",
            "pitch": "保洁报价前常要反复确认哪些项目？可让 AI 先整理服务范围，再由您核对。方便看一条模拟工单吗？",
            "subject": "An AI assistant for cleaning requests",
            "body": f"{greeting}\n\nAI could summarize room counts, cleaning tasks and preferred times for your team to review before quoting.\n\n" + _CTA,
        })
    return {
        "recipient": next((e.strip() for e in place.get("emails") or [] if isinstance(e, str) and e.strip()), ""),
        "subject": draft["subject"], "body": _with_hook(_with_sample(draft["body"], note), hook_url),
        "solution": draft["solution"], "pitch": draft["pitch"],
        "example": f"模拟案例：客户留言“{inquiry}”。AI 提取需求和待确认项，生成摘要，交由{action}。",
    }


def feedback_suggestions(feedback: str) -> list[str]:
    if feedback == "negative":
        return ["收到负反馈：先核对拒绝原因，尊重退订；若场景不符，下次改用更贴近客户需求的示例。"]
    return []


def evaluate(place: dict, mail: dict) -> dict:
    """Each check contributes points only to its own weighted dimension."""
    subject, body, solution, pitch, example = (
        (mail.get(k) or "").strip() for k in ("subject", "body", "solution", "pitch", "example")
    )
    name = (place.get("name") or "").strip()
    _, _, _, pattern = _case(place)
    text = "\n".join((subject, body, solution, pitch, example))
    opportunity = any(o and o in solution for o in place.get("ai_opportunities") or [])
    matched = bool(pattern and re.search(pattern, solution + " " + body + " " + subject, re.I))
    claim = bool(_CLAIM.search(text))
    invite = _INVITE.search(body)
    scores = {}
    suggestions = []

    def check(key, points, passed, tip):
        scores[key] = scores.get(key, 0) + (points if passed else 0)
        if not passed:
            suggestions.append(tip)

    check("匹配度", 10, name and name.casefold() in (subject + "\n" + body).casefold(), "在称呼或主题中写明企业名称。")
    check("匹配度", 10, matched or opportunity, "结合企业行业或已分析的 AI 机会，点明具体业务场景。")
    check("匹配度", 5, re.search(r"\b(?:AI|chatbot|virtual assistant)\b", body, re.I), "在英文正文说明 AI 的角色。")
    check("可实施性", 10, re.search(r"试点|脱敏|输入|接入|从.{1,16}中", solution) and
          re.search(r"生成|整理|提取|分类|标记|汇总|草拟", solution), "写清用什么输入试点、AI 输出什么。")
    check("可实施性", 10, re.search(r"人工|员工|前台|团队|专人", solution) and
          re.search(r"核对|审核|复核|把关|确认|审阅", solution), "标明由谁复核后再对外回复。")
    check("商业价值", 10, not claim and re.search(r"耗时|处理时间|响应时间|漏项|转化率|跟进率|用时|漏接", solution), "用处理耗时或漏项数衡量价值，不承诺业绩。")
    check("商业价值", 10, not claim and re.search(r"对比|比较|基线|试点前后", solution), "对比试点前后同类咨询的指标。")
    check("案例", 10, not claim and "模拟" in example and len(example) >= 25 and
          re.search(r"交由|转交|核对|确认|复核|转给|生成", example), "补一个标明模拟的客户请求和交接动作。")
    check("案例", 5, not claim and _SAMPLE.search(body), "正文加入简短英文假设示例，避免写成真实业绩。")
    check("话术", 4, 6 <= len(subject) <= 100 and 20 <= len(body.split()) <= 130
          and re.search(r"\b(hello|hi|dear|hey)\b", body, re.I), "使用简洁的英文主题和称呼，正文建议控制在 20–130 词。")
    check("话术", 6, len(pitch) >= 20 and re.search(r"[？?]", pitch), "话术先询问当前做法，再提出试点。")
    check("邀约", 6, invite, "在英文结尾邀请对方看演示或短聊。")
    check("邀约", 4, invite and re.search(r"\b\d{1,2}[- ]?min", body, re.I), "给出短会时长，例如 15 分钟。")
    if not re.fullmatch(r"[^@\s,;<>]+@[^@\s,;<>]+\.[^@\s,;<>]+", mail.get("recipient") or ""):
        suggestions.append("请核对并填写一个有效的收件邮箱。")
    if claim:
        suggestions.insert(0, "删除未经核实的实绩、百分比或保证性表述。")
    suggestions[:0] = feedback_suggestions(mail.get("feedback") or "none")
    return {"score": sum(scores.values()), "scores": scores, "suggestions": suggestions}


def optimize(place: dict, mail: dict, hook_url: str = "") -> dict:
    base = generate(place, hook_url)
    result = {key: mail.get(key) if (mail.get(key) or "").strip() else value for key, value in base.items()}
    scores = evaluate(place, result)["scores"]
    if scores["可实施性"] < 20 or scores["匹配度"] < 20:
        if base["solution"] not in result["solution"]:
            result["solution"] += "\n" + base["solution"]
    metric = "对比试点前后同类咨询的平均处理时间和漏项数。"
    if scores["商业价值"] < 20 and metric not in result["solution"]:
        result["solution"] += "\n" + metric
    if scores["话术"] < 6 and base["pitch"] not in result["pitch"]:
        result["pitch"] += "\n" + base["pitch"]
    if scores["案例"] < 10 and base["example"] not in result["example"]:
        result["example"] += "\n" + base["example"]

    body = result["body"]
    name = (place.get("name") or "").strip()
    if name and name in base["subject"] and name.casefold() not in (result["subject"] + body).casefold():
        result["subject"] += f" — {name}"
    body = _with_sample(body, _case(place)[2])
    if not _INVITE.search(body):
        body = _insert(body, _CTA)
    result["body"] = _with_hook(body, hook_url)
    return result
