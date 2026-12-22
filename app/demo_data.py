"""12 fictional demo businesses (3 queries x 4) for fully offline demo mode.

All names, phone numbers, addresses, websites (.example) and social handles are fictional.
"""
from __future__ import annotations

import copy
from typing import Any
from urllib.parse import quote_plus

DEMO_ANALYZED_BY = "演示数据（预置 AI 分析）"
DEMO_SOURCE_LABEL = "演示数据（虚构示例）"
DEMO_TASK_TITLE = "离线演示 · 海外企业线索（虚构示例）"

Q_COFFEE = "coffee shops in Berlin, Germany"
Q_DENTAL = "dental clinics in Sydney, Australia"
Q_PLUMBING = "plumbing services in Austin, Texas, USA"

HOURS_COFFEE_STANDARD = {
    "Monday": "7:30 AM–6:00 PM",
    "Tuesday": "7:30 AM–6:00 PM",
    "Wednesday": "7:30 AM–6:00 PM",
    "Thursday": "7:30 AM–6:00 PM",
    "Friday": "7:30 AM–6:30 PM",
    "Saturday": "8:00 AM–6:30 PM",
    "Sunday": "9:00 AM–5:00 PM",
}
HOURS_DENTAL_STANDARD = {
    "Monday": "8:00 AM–6:00 PM",
    "Tuesday": "8:00 AM–6:00 PM",
    "Wednesday": "8:00 AM–6:00 PM",
    "Thursday": "8:00 AM–7:00 PM",
    "Friday": "8:00 AM–5:00 PM",
    "Saturday": "9:00 AM–1:00 PM",
    "Sunday": "Closed",
}
HOURS_PLUMBING_STANDARD = {
    "Monday": "7:00 AM–6:00 PM",
    "Tuesday": "7:00 AM–6:00 PM",
    "Wednesday": "7:00 AM–6:00 PM",
    "Thursday": "7:00 AM–6:00 PM",
    "Friday": "7:00 AM–6:00 PM",
    "Saturday": "8:00 AM–4:00 PM",
    "Sunday": "Closed",
}
HOURS_24_7 = {d: "Open 24 hours" for d in (
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"
)}


def _place(
    *,
    place_key: str,
    name: str,
    category: str,
    industry: str,
    description: str,
    positioning: str,
    ai_opportunities: list[str],
    phone: str,
    website: str,
    emails: list[str],
    address: str,
    rating: float,
    reviews: int,
    price: str,
    hours: dict[str, str],
    latitude: float,
    longitude: float,
    plus_code: str,
    source_query: str,
    facebook: str = "",
    instagram: str = "",
    linkedin: str = "",
    twitter: str = "",
    youtube: str = "",
    tiktok: str = "",
    highlights: list[str] | None = None,
) -> dict[str, Any]:
    maps_url = "https://www.google.com/maps/search/?api=1&query=" + quote_plus(name)
    return {
        "place_key": place_key,
        "name": name,
        "category": category,
        "industry": industry,
        "description": description,
        "positioning": positioning,
        "ai_opportunities": list(ai_opportunities),
        "phone": phone,
        "website": website,
        "emails": list(emails),
        "facebook": facebook,
        "instagram": instagram,
        "linkedin": linkedin,
        "twitter": twitter,
        "youtube": youtube,
        "tiktok": tiktok,
        "address": address,
        "rating": rating,
        "reviews": reviews,
        "price": price,
        "hours": dict(hours),
        "latitude": latitude,
        "longitude": longitude,
        "plus_code": plus_code,
        "maps_url": maps_url,
        "source_query": source_query,
        "is_demo": 1,
        "analyzed_by": DEMO_ANALYZED_BY,
        "extra": {"demo": True, "highlights": list(highlights or [])},
    }


COFFEE_PLACES: list[dict[str, Any]] = [
    _place(
        place_key="demo-de-nordhain-coffee",
        name="Nordhain Coffee Roasters",
        category="Coffee shop",
        industry="咖啡/餐饮",
        description=(
            "Nordhain Coffee Roasters 是位于柏林 Prenzlauer Berg 的精品咖啡烘焙商与门店，主打自家浅烘单品豆和手冲、意式咖啡。"
            "店内同时销售咖啡豆与挂耳包，并提供周末杯测品鉴活动，是当地咖啡爱好者常去的社区据点。"
        ),
        positioning=(
            "位于 Berlin 的精品咖啡烘焙与门店品牌，Google 评分 4.8（642 条评论）；官网、邮箱与 Instagram/Facebook 渠道齐全。"
            "线上零售与门店引流兼具，口碑突出，适合优先切入 AI 客服、内容营销与订阅复购。"
        ),
        ai_opportunities=[
            "在官网增加 AI 生成的咖啡豆多语言详情页与风味推荐问答，把到店客与线上访客转化为咖啡豆订阅客户。",
            "部署 AI 客服助手回答豆种、研磨度、配送与营业时间问题，并引导预约周末杯测品鉴活动。",
            "用 AI 汇总 Google 评论与社媒评论，提炼最受欢迎的风味与常见抱怨，辅助新品烘焙与排班。",
            "用 AI 根据历史订单生成订阅提醒与节日礼盒营销邮件，提高复购率。",
        ],
        phone="+49 30 5550142",
        website="https://nordhain-coffee.example",
        emails=["hello@nordhain-coffee.example"],
        facebook="https://www.facebook.com/nordhaincoffee",
        instagram="https://www.instagram.com/nordhaincoffee",
        address="Kastanienallee 42, 10435 Berlin, Germany",
        rating=4.8,
        reviews=642,
        price="€€",
        hours=HOURS_COFFEE_STANDARD,
        latitude=52.5379,
        longitude=13.4097,
        plus_code="9F4MGQ5F+2X",
        source_query=Q_COFFEE,
        highlights=["自有烘焙工坊", "周末杯测活动"],
    ),
    _place(
        place_key="demo-de-cafe-lindenhof",
        name="Café Lindenhof",
        category="Cafe",
        industry="咖啡/餐饮",
        description=(
            "Café Lindenhof 是柏林 Kreuzberg 的一家社区咖啡馆，以手作蛋糕、早餐拼盘和自家拼配咖啡闻名。"
            "店内空间温馨，常有自由职业者在此办公，同时提供外带与咖啡豆零售。"
        ),
        positioning=(
            "位于 Berlin 的社区型咖啡馆，Google 评分 4.6（318 条评论）；已有官网、邮箱和 Instagram，但缺少线上预订与会员运营。"
            "客单价亲民、回头客稳定，适合用 AI 补齐内容运营与预约转化。"
        ),
        ai_opportunities=[
            "用 AI 生成每日/每周菜单海报与 Instagram 图文、短视频脚本，减少店主的内容创作时间。",
            "部署轻量 AI 预约/订位助手，支持多人早餐与包场咨询，自动回复常见问题并收集联系方式。",
            "用 AI 分析评论中的高峰时段与菜品反馈，优化排班和菜单结构。",
            "用 AI 生成会员积分与生日优惠邮件，提升社区老客的复购频次。",
        ],
        phone="+49 30 5550178",
        website="https://cafe-lindenhof.example",
        emails=["kontakt@cafe-lindenhof.example"],
        facebook="https://www.facebook.com/cafelindenhof",
        instagram="https://www.instagram.com/cafelindenhof",
        address="Oranienstraße 88, 10969 Berlin, Germany",
        rating=4.6,
        reviews=318,
        price="€",
        hours={
            "Monday": "8:00 AM–5:00 PM",
            "Tuesday": "8:00 AM–5:00 PM",
            "Wednesday": "8:00 AM–5:00 PM",
            "Thursday": "8:00 AM–5:00 PM",
            "Friday": "8:00 AM–6:00 PM",
            "Saturday": "9:00 AM–6:00 PM",
            "Sunday": "9:00 AM–4:00 PM",
        },
        latitude=52.5031,
        longitude=13.4167,
        plus_code="9F4MCQ23+7M",
        source_query=Q_COFFEE,
        highlights=["手作蛋糕", "社区常客"],
    ),
    _place(
        place_key="demo-de-morgenrot-bakery",
        name="Morgenrot Bakery & Brunch",
        category="Bakery",
        industry="咖啡/餐饮",
        description=(
            "Morgenrot Bakery & Brunch 位于柏林 Mitte，是一家现烤面包房兼早午餐餐厅，招牌为酸面包、肉桂卷和周末早午餐拼盘。"
            "门店同时承接生日蛋糕与办公室茶歇预订，上午和周末客流集中。"
        ),
        positioning=(
            "位于 Berlin 的烘焙与早午餐门店，Google 评分 4.7（891 条评论）；官网、邮箱与 Instagram/Facebook 运营完善。"
            "评论量大、团单需求明确，适合通过 AI 提升预订转化、评论洞察与 B 端团单拓展。"
        ),
        ai_opportunities=[
            "部署 AI 蛋糕/茶歇预订助手，自动收集日期、人数、口味与预算并生成询价摘要发给店员。",
            "用 AI 分析 891 条 Google 评论，提炼最受欢迎的烘焙单品和排队、服务痛点，指导备货与排班。",
            "用 AI 批量生成多语言菜单描述与早午餐推广文案，覆盖游客和国际客群。",
            "用 AI 根据节假日与企业客户历史订单生成茶歇营销邮件，拓展 B 端团单。",
        ],
        phone="+49 30 5550199",
        website="https://morgenrot-bakery.example",
        emails=["hallo@morgenrot-bakery.example", "events@morgenrot-bakery.example"],
        facebook="https://www.facebook.com/morgenrotbakery",
        instagram="https://www.instagram.com/morgenrotbakery",
        tiktok="https://www.tiktok.com/@morgenrotbakery",
        address="Rosenthaler Straße 31, 10178 Berlin, Germany",
        rating=4.7,
        reviews=891,
        price="€€",
        hours={
            "Monday": "7:00 AM–6:00 PM",
            "Tuesday": "7:00 AM–6:00 PM",
            "Wednesday": "7:00 AM–6:00 PM",
            "Thursday": "7:00 AM–6:00 PM",
            "Friday": "7:00 AM–6:00 PM",
            "Saturday": "8:00 AM–5:00 PM",
            "Sunday": "8:00 AM–4:00 PM",
        },
        latitude=52.5264,
        longitude=13.4017,
        plus_code="9F4MGQ8G+8R",
        source_query=Q_COFFEE,
        highlights=["现烤酸面包", "企业茶歇团单"],
    ),
    _place(
        place_key="demo-de-kaffeewerk",
        name="Kaffeewerk Charlottenburg",
        category="Coffee shop",
        industry="咖啡/餐饮",
        description=(
            "Kaffeewerk Charlottenburg 是一家兼顾门店与咖啡豆批发的社区咖啡馆，为周边餐厅、办公室和家庭提供咖啡豆供应与咖啡机清洁服务。"
            "门店提供早餐和轻食，工作日早晨以通勤客为主。"
        ),
        positioning=(
            "位于 Berlin 的咖啡零售与批发商，Google 评分 4.5（156 条评论）；官网上线但社媒仅运营 Facebook，线上获客渠道不均衡。"
            "B 端批发与本地家庭客户并重，适合用 AI 强化询价转化与内容运营。"
        ),
        ai_opportunities=[
            "用 AI 生成面向餐厅与办公室的批发方案介绍页和多语言邮件模板，主动拓展 B 端咖啡豆客户。",
            "部署 AI 询价助手，自动收集客户所需豆种、数量与配送地址，减少邮件往返。",
            "用 AI 生成 Instagram/Facebook 内容日历与咖啡知识短视频脚本，补齐社媒运营短板。",
            "用 AI 根据批发客户采购周期生成补货提醒邮件，提高客户留存与复购。",
        ],
        phone="+49 30 5550166",
        website="https://kaffeewerk-cb.example",
        emails=["info@kaffeewerk-cb.example"],
        facebook="https://www.facebook.com/kaffeewerkcharlottenburg",
        linkedin="https://www.linkedin.com/company/kaffeewerk-charlottenburg",
        address="Wilmersdorfer Straße 54, 10627 Berlin, Germany",
        rating=4.5,
        reviews=156,
        price="€€",
        hours={
            "Monday": "7:00 AM–5:00 PM",
            "Tuesday": "7:00 AM–5:00 PM",
            "Wednesday": "7:00 AM–5:00 PM",
            "Thursday": "7:00 AM–5:00 PM",
            "Friday": "7:00 AM–5:00 PM",
            "Saturday": "9:00 AM–3:00 PM",
            "Sunday": "Closed",
        },
        latitude=52.5068,
        longitude=13.3065,
        plus_code="9F4MCQ44+5H",
        source_query=Q_COFFEE,
        highlights=["咖啡豆批发", "咖啡机清洁"],
    ),
]

DENTAL_PLACES: list[dict[str, Any]] = [
    _place(
        place_key="demo-au-harbourview-dental",
        name="Harbourview Dental Studio",
        category="Dental clinic",
        industry="牙科/正畸",
        description=(
            "Harbourview Dental Studio 是位于悉尼 CBD 的综合牙科诊所，提供常规检查、洗牙、补牙、种植牙与牙齿美白等服务。"
            "诊所采用数字化口腔扫描和当日急诊预约，服务对象包括周边上班族和家庭客户。"
        ),
        positioning=(
            "位于 Sydney 的综合牙科诊所，Google 评分 4.9（1,248 条评论）；官网、邮箱与 Instagram/LinkedIn 运营成熟。"
            "口碑突出、评论量大，适合用 AI 提升预约转化、评论洞察与高价值项目跟进。"
        ),
        ai_opportunities=[
            "部署 AI 初诊分诊与预约助手，自动收集症状、保险与可约时间，减少前台电话量。",
            "用 AI 分析 1,248 条评论中的好评关键词（医生耐心、环境整洁），生成官网信任素材与社媒文案。",
            "针对种植牙与美白等高价值项目，用 AI 生成个性化跟进邮件与短信序列，提升到诊与成交率。",
            "用 AI 自动生成常见问题（价格、保险、停车、急诊）回复，统一官网客服与 Google 评论回复。",
        ],
        phone="+61 2 5550 2041",
        website="https://harbourview-dental.example",
        emails=["reception@harbourview-dental.example"],
        instagram="https://www.instagram.com/harbourviewdental",
        linkedin="https://www.linkedin.com/company/harbourview-dental-studio",
        address="Level 4, 120 Pitt Street, Sydney NSW 2000, Australia",
        rating=4.9,
        reviews=1248,
        price="$$",
        hours=HOURS_DENTAL_STANDARD,
        latitude=-33.8688,
        longitude=151.2073,
        plus_code="4RRH4646+XG",
        source_query=Q_DENTAL,
        highlights=["数字化口腔扫描", "当日急诊预约"],
    ),
    _place(
        place_key="demo-au-bondi-smile",
        name="Bondi Smile Orthodontics",
        category="Orthodontist",
        industry="牙科/正畸",
        description=(
            "Bondi Smile Orthodontics 是悉尼 Bondi Junction 的正畸专科诊所，专注青少年与成人牙齿矫正，包括金属牙套、陶瓷牙套和隐形矫正方案。"
            "诊所提供免费初诊评估和分期付款计划，家长与年轻客群占比较高。"
        ),
        positioning=(
            "位于 Sydney 的牙齿正畸专科，Google 评分 4.8（534 条评论）；官网与 Instagram、Facebook、YouTube 均有运营。"
            "客单价高、决策周期长，适合用 AI 做科普内容营销、初诊预约与潜在患者培育。"
        ),
        ai_opportunities=[
            "用 AI 生成隐形矫正与传统牙套的科普对比内容及患者案例，持续更新官网与 YouTube 视频脚本。",
            "部署 AI 初诊预约助手，解答分期付款、疗程时长等常见问题并收集潜在患者信息。",
            "用 AI 对咨询未到诊的潜在患者自动发送分阶段跟进邮件，提高初诊预约率。",
            "用 AI 汇总评论和咨询记录，提炼家长最关心的问题并生成 FAQ 与社媒短视频脚本。",
        ],
        phone="+61 2 5550 2188",
        website="https://bondismile-ortho.example",
        emails=["hello@bondismile-ortho.example"],
        facebook="https://www.facebook.com/bondismileortho",
        instagram="https://www.instagram.com/bondismileortho",
        youtube="https://www.youtube.com/@bondismileortho",
        address="Suite 3, 158 Oxford Street, Bondi Junction NSW 2022, Australia",
        rating=4.8,
        reviews=534,
        price="$$$",
        hours={
            "Monday": "8:30 AM–5:30 PM",
            "Tuesday": "8:30 AM–5:30 PM",
            "Wednesday": "8:30 AM–5:30 PM",
            "Thursday": "8:30 AM–6:30 PM",
            "Friday": "8:30 AM–5:00 PM",
            "Saturday": "9:00 AM–1:00 PM",
            "Sunday": "Closed",
        },
        latitude=-33.8915,
        longitude=151.25,
        plus_code="4RRH47R2+2F",
        source_query=Q_DENTAL,
        highlights=["青少年与成人正畸", "免费初诊评估"],
    ),
    _place(
        place_key="demo-au-northshore-dental",
        name="Northshore Family Dental",
        category="Dental clinic",
        industry="牙科/正畸",
        description=(
            "Northshore Family Dental 是位于悉尼 Chatswood 的家庭牙科诊所，为各年龄段患者提供检查、儿童牙科、牙周护理、根管治疗与假牙修复服务。"
            "诊所提供普通话与粤语服务，周边华人家庭客户较多。"
        ),
        positioning=(
            "位于 Sydney 的家庭牙科诊所，Google 评分 4.7（712 条评论）；支持多语言服务，官网与 Facebook、LinkedIn 已建立。"
            "家庭客户基础扎实，适合用 AI 强化多语言获客与定期复查提醒。"
        ),
        ai_opportunities=[
            "部署中英双语的 AI 预约与咨询助手，回答洗牙、儿童牙科与保险问题，覆盖华人与本地家庭客户。",
            "用 AI 生成中英双语口腔护理科普文章与节日提醒（如开学季检查），提升本地搜索与社媒转发。",
            "用 AI 根据就诊记录生成定期洗牙与复查提醒邮件/短信，提升复诊率。",
            "用 AI 自动回复 Google 评论并生成多语言回复模板，维护本地口碑。",
        ],
        phone="+61 2 5550 2310",
        website="https://northshore-familydental.example",
        emails=["admin@northshore-familydental.example", "bookings@northshore-familydental.example"],
        facebook="https://www.facebook.com/northshorefamilydental",
        linkedin="https://www.linkedin.com/company/northshore-family-dental",
        address="Shop 5, 432 Victoria Avenue, Chatswood NSW 2067, Australia",
        rating=4.7,
        reviews=712,
        price="$$",
        hours=HOURS_DENTAL_STANDARD,
        latitude=-33.7969,
        longitude=151.1831,
        plus_code="4RRH25QM+76",
        source_query=Q_DENTAL,
        highlights=["中英双语服务", "儿童牙科"],
    ),
    _place(
        place_key="demo-au-clearsmile",
        name="ClearSmile Invisalign Centre",
        category="Orthodontist",
        industry="牙科/正畸",
        description=(
            "ClearSmile Invisalign Centre 是位于悉尼 Parramatta 的隐形矫正中心，主推隐形牙套方案与数字化牙齿矫正评估。"
            "中心提供在线 3D 牙齿模拟预览，吸引年轻上班族和学生客群。"
        ),
        positioning=(
            "位于 Sydney 的隐形矫正专科中心，Google 评分 4.6（289 条评论）；官网、邮箱与 Instagram/TikTok/YouTube 运营活跃。"
            "线上流量基础好，适合用 AI 提升在线评估转化与社媒内容种草。"
        ),
        ai_opportunities=[
            "部署 AI 在线评估助手，根据用户上传的牙齿照片和描述给出初步建议并引导预约 3D 口扫。",
            "用 AI 批量生成 TikTok/Instagram 短视频脚本与患者案例文案，放大社交媒体种草效果。",
            "用 AI 分析咨询与评论数据，识别价格、疗程与疼痛感等核心顾虑，自动生成 FAQ 与跟进话术。",
            "用 AI 生成广告落地页多语言版本并对咨询线索评分，优先跟进高意向客户。",
        ],
        phone="+61 2 5550 2477",
        website="https://clearsmile-centre.example",
        emails=["smile@clearsmile-centre.example"],
        instagram="https://www.instagram.com/clearsmilecentre",
        tiktok="https://www.tiktok.com/@clearsmilecentre",
        youtube="https://www.youtube.com/@clearsmilecentre",
        address="Level 2, 275 Church Street, Parramatta NSW 2150, Australia",
        rating=4.6,
        reviews=289,
        price="$$$",
        hours={
            "Monday": "9:00 AM–5:30 PM",
            "Tuesday": "9:00 AM–5:30 PM",
            "Wednesday": "9:00 AM–5:30 PM",
            "Thursday": "9:00 AM–6:30 PM",
            "Friday": "9:00 AM–5:00 PM",
            "Saturday": "9:00 AM–2:00 PM",
            "Sunday": "Closed",
        },
        latitude=-33.815,
        longitude=151.0011,
        plus_code="4RRH6252+3C",
        source_query=Q_DENTAL,
        highlights=["3D 牙齿模拟预览", "隐形矫正专科"],
    ),
]

PLUMBING_PLACES: list[dict[str, Any]] = [
    _place(
        place_key="demo-us-lonestar-plumbing",
        name="Lone Star Plumbing Co.",
        category="Plumber",
        industry="管道/水电/本地服务",
        description=(
            "Lone Star Plumbing Co. 是奥斯汀本地的一家综合管道维修公司，服务涵盖水龙头与马桶维修、管道更换、排水系统安装和商业厨房管道维护。"
            "团队拥有持证技师，服务范围覆盖奥斯汀市区及周边郊区。"
        ),
        positioning=(
            "位于 Austin 的综合管道维修服务商，Google 评分 4.8（516 条评论）；官网、邮箱和 Facebook/LinkedIn 均已建立。"
            "家庭与商业客户并重，适合用 AI 降低漏接电话并拓展本地搜索流量。"
        ),
        ai_opportunities=[
            "部署 7×24 小时 AI 接线助手，自动判断故障类型与紧急程度、记录地址并生成派单摘要，避免漏接晚间来电。",
            "用 AI 按服务区域和故障类型（马桶、水龙头、下水道）批量生成本地 SEO 落地页，提升奥斯汀各社区搜索排名。",
            "用 AI 自动回复 Google 评论与官网询价，生成透明报价说明模板，缩短首次响应时间。",
            "用 AI 分析工单记录，识别高毛利服务并生成季节性维护提醒邮件。",
        ],
        phone="+1 512-555-0142",
        website="https://lonestar-plumbing.example",
        emails=["service@lonestar-plumbing.example"],
        facebook="https://www.facebook.com/lonestarplumbingco",
        linkedin="https://www.linkedin.com/company/lone-star-plumbing-co",
        address="2200 South Congress Avenue, Austin, TX 78704, USA",
        rating=4.8,
        reviews=516,
        price="$$",
        hours=HOURS_PLUMBING_STANDARD,
        latitude=30.245,
        longitude=-97.75,
        plus_code="8624WR2X+2M",
        source_query=Q_PLUMBING,
        highlights=["持证技师", "商业厨房管道"],
    ),
    _place(
        place_key="demo-us-rapidflow",
        name="RapidFlow Emergency Plumbing",
        category="Plumber",
        industry="管道/水电/本地服务",
        description=(
            "RapidFlow Emergency Plumbing 专注奥斯汀地区的紧急管道服务，包括爆管抢修、污水倒灌、热水器故障和夜间漏水处理，全年 24 小时接单。"
            "公司以快速响应和透明报价著称，主要客户为遇到突发故障的家庭和物业管理者。"
        ),
        positioning=(
            "位于 Austin 的 24 小时紧急管道服务商，Google 评分 4.7（823 条评论）；官网、邮箱与 Facebook、Instagram 运营完善。"
            "应急需求转化快，适合用 AI 提升夜间接单效率与紧急场景搜索曝光。"
        ),
        ai_opportunities=[
            "部署 AI 紧急分诊电话/聊天助手，7×24 小时识别爆管、污水倒灌等高风险情况并即时通知值班技师。",
            "用 AI 分析 823 条评论与工单，提炼常见故障原因，生成季节性预防提醒（寒潮防冻、节假日用水）。",
            "用 AI 自动生成按紧急场景（夜间漏水、热水器故障）划分的广告落地页与 FAQ，提高紧急搜索转化率。",
            "用 AI 自动回复评论并向物业经理客户发送定期维护提醒邮件。",
        ],
        phone="+1 512-555-0199",
        website="https://rapidflow-emergency.example",
        emails=["dispatch@rapidflow-emergency.example"],
        facebook="https://www.facebook.com/rapidflowemergency",
        instagram="https://www.instagram.com/rapidflowemergency",
        address="4100 North Lamar Boulevard, Austin, TX 78756, USA",
        rating=4.7,
        reviews=823,
        price="$$$",
        hours=HOURS_24_7,
        latitude=30.318,
        longitude=-97.739,
        plus_code="862484R6+3Q",
        source_query=Q_PLUMBING,
        highlights=["24 小时紧急服务", "透明报价"],
    ),
    _place(
        place_key="demo-us-cedarcreek",
        name="Cedar Creek Water Heaters & Drains",
        category="Plumber",
        industry="管道/水电/本地服务",
        description=(
            "Cedar Creek Water Heaters & Drains 位于奥斯汀北部 Round Rock，专注热水器安装与维修、下水道疏通和排水管道清洗。"
            "公司提供无水箱热水器评估与年度管道保养计划，服务对象以独栋住宅业主为主。"
        ),
        positioning=(
            "位于 Austin 的热水器与管道疏通专修商，Google 评分 4.6（274 条评论）；官网、邮箱与 Facebook/YouTube 有运营。"
            "业务细分明确，适合用 AI 强化本地搜索内容与年度保养套餐销售。"
        ),
        ai_opportunities=[
            "用 AI 生成热水器选型指南与「无水箱 vs 储水式」对比内容，配合 YouTube 视频脚本吸引有更换需求的业主。",
            "部署 AI 询价助手，收集热水器类型、故障现象与房屋情况，自动生成预估报价区间。",
            "用 AI 按季度生成管道保养提醒邮件，把一次性维修客户转化为年度保养计划订阅用户。",
            "用 AI 按服务社区（Round Rock、Cedar Park）生成本地 SEO 落地页与案例文案。",
        ],
        phone="+1 512-555-0173",
        website="https://cedarcreek-waterheaters.example",
        emails=["office@cedarcreek-waterheaters.example"],
        facebook="https://www.facebook.com/cedarcreekwaterheaters",
        youtube="https://www.youtube.com/@cedarcreekwaterheaters",
        address="1700 Round Rock Avenue, Round Rock, TX 78681, USA",
        rating=4.6,
        reviews=274,
        price="$$",
        hours=HOURS_PLUMBING_STANDARD,
        latitude=30.5083,
        longitude=-97.6789,
        plus_code="8624225F+9D",
        source_query=Q_PLUMBING,
        highlights=["热水器专修", "年度管道保养"],
    ),
    _place(
        place_key="demo-us-leakguard",
        name="LeakGuard Detection Services",
        category="Leak detection service",
        industry="管道/水电/本地服务",
        description=(
            "LeakGuard Detection Services 是奥斯汀的专业漏水检测公司，使用声波探测、热成像和管道内窥设备定位墙体与地下的隐蔽漏水点，并提供维修方案与保险理赔报告。"
            "客户包括住宅业主、物业公司和保险公司。"
        ),
        positioning=(
            "位于 Austin 的专业漏水检测服务商，Google 评分 4.9（148 条评论）；官网、邮箱与 LinkedIn/Facebook/Instagram 齐全。"
            "技术门槛与客单价较高，适合用 AI 做专业内容营销与 B 端获客。"
        ),
        ai_opportunities=[
            "用 AI 将检测案例（热成像图、检测报告）整理成专业文章与 LinkedIn 案例帖，吸引物业经理和保险理赔人员。",
            "用 AI 生成面向业主的漏水自查指南与预约表单问答，降低非紧急咨询并筛选高意向线索。",
            "用 AI 为保险理赔场景生成标准化报告摘要模板，减少文书整理时间。",
            "用 AI 自动回复 Google 评论并跟进 B 端合作线索，维护高评分口碑。",
        ],
        phone="+1 512-555-0128",
        website="https://leakguard-detection.example",
        emails=["info@leakguard-detection.example", "reports@leakguard-detection.example"],
        linkedin="https://www.linkedin.com/company/leakguard-detection",
        facebook="https://www.facebook.com/leakguarddetection",
        instagram="https://www.instagram.com/leakguarddetection",
        address="500 East Ben White Boulevard, Austin, TX 78745, USA",
        rating=4.9,
        reviews=148,
        price="$$$",
        hours={
            "Monday": "8:00 AM–6:00 PM",
            "Tuesday": "8:00 AM–6:00 PM",
            "Wednesday": "8:00 AM–6:00 PM",
            "Thursday": "8:00 AM–6:00 PM",
            "Friday": "8:00 AM–6:00 PM",
            "Saturday": "9:00 AM–2:00 PM",
            "Sunday": "Closed",
        },
        latitude=30.226,
        longitude=-97.766,
        plus_code="86246RFM+2H",
        source_query=Q_PLUMBING,
        highlights=["热成像漏水检测", "保险理赔报告"],
    ),
]

DEMO_GROUPS: list[dict[str, Any]] = [
    {"query": Q_COFFEE, "label": "柏林咖啡店", "places": COFFEE_PLACES},
    {"query": Q_DENTAL, "label": "悉尼牙科诊所", "places": DENTAL_PLACES},
    {"query": Q_PLUMBING, "label": "奥斯汀管道服务", "places": PLUMBING_PLACES},
]


def demo_queries() -> list[str]:
    return [g["query"] for g in DEMO_GROUPS]


def all_demo_places() -> list[dict[str, Any]]:
    """Return deep copies of all 12 demo places in group order."""
    out: list[dict[str, Any]] = []
    for group in DEMO_GROUPS:
        for place in group["places"]:
            out.append(copy.deepcopy(place))
    return out


def demo_places_by_query(query: str) -> list[dict[str, Any]]:
    for group in DEMO_GROUPS:
        if group["query"] == query:
            return copy.deepcopy(group["places"])
    return []


def export_demo_examples(out_dir: Any = None) -> dict[str, Any]:
    """Write demo_results.{csv,xlsx,json} using the exporter; returns paths and count."""
    from pathlib import Path

    from . import exporter
    from .config import EXAMPLES_DIR

    target = Path(out_dir) if out_dir else EXAMPLES_DIR
    target.mkdir(parents=True, exist_ok=True)
    places = all_demo_places()
    paths = {
        "csv": target / "demo_results.csv",
        "xlsx": target / "demo_results.xlsx",
        "json": target / "demo_results.json",
    }
    paths["csv"].write_bytes(exporter.export_csv(places))
    paths["xlsx"].write_bytes(exporter.export_xlsx(places))
    paths["json"].write_bytes(exporter.export_json(places))
    return {"count": len(places), "paths": {k: str(v) for k, v in paths.items()}}
