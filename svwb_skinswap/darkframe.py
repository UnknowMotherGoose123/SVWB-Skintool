# -*- coding: utf-8 -*-
"""暗金卡框：让「有暗金框版本」的卡显示官方暗金框。

官方的卡框不是卡面资源：游戏按主数据 CardStyleResource 的第 5 列（FrameId）去加载
Card/Frame/{FrameId:03d}/ 下的贴图和材质。有暗金框版本的卡，资源索引里有两套风格：
基础风格（FrameId=0）和暗金风格（FrameId=101），两套卡面资源其实一样，只有卡框不同。

但只改原有行的 FrameId 不够，也会改坏别的显示（比如战场上的衍生物会跟着来源卡的风格
显示边框）：集合等界面显示卡框时，用的是「玩家给这张卡装备的风格」（CardStyleId），
没装备时传的是 CardStyleId.None 哨兵，按 (StyleId, CardId) 精确查查不到行，游戏就直接
走默认银色框。所以这里补一行 StyleId = 哨兵值、FrameId = 101 的卡框行，让「没装备风格」
的查询也能命中；原有风格行一律不动。没有暗金框版本的卡完全不动。

哨兵值官方没有公开，这里按最可能的 0 / -1 两个都补一行（多出来的那行没有代码会查到，
不影响游戏）。补几百行后主数据会比原来大十几字节，`core.fit_size` 会自动把最大的几张表
重新高强度压缩一遍腾出空间。全程只改主数据，不改游戏代码和资源。
"""

GOLD_FRAME = 101
SENTINELS = (0, -1)            # 猜测的 CardStyleId.None 数值（0 = 结构体默认值，-1 = 常见的「无效」值）


def is_main_card(cid):
    """卡本身（普通版 …0、闪卡版 …1，以及欢迎卡/初始卡组等同名副本），不是它带出来的关联卡。
    官方一套暗金风格里还带着这张卡的纹章（「纹章：…」）、激奏形态（「激奏：…」），卡号末位是 2、3：
    它们只在「装备了暗金风格的那张卡」召唤出来时才跟着显示暗金框；给它们也补「没装备风格也用暗金框」，
    对手的、别的卡做出来的同名纹章也全变成暗金框（2026-12-01 用户：「有一些没有暗金框的卡片也错误的获得了暗金边框」）。"""
    return int(cid) % 10 in (0, 1)


def _token_ids(mm):
    """衍生物卡（卡表第 4 列卡包编号 8xxxx，比如 81001）：一套暗金风格里还带着主卡召唤/变出来的衍生物
    （风格 1010410 = 主卡 10124110 + 衍生物 86224110 及复刻），它们只在「装备了暗金风格的主卡」做出来时才跟着
    显示暗金框；不能给它们补「没装备风格也用暗金框」（2026-12-02 用户：「有些没有暗金框的也显示了暗金框」）。
    复刻版（第 2 列指向原卡）按原卡算。"""
    try:
        cm = {r[0]: r for r in mm.table('CardMaster')}
    except Exception:
        return set()
    out = set()
    for cid, r in cm.items():
        base = cm.get(r[1], r)
        try:
            if int(base[3]) >= 80000:
                out.add(cid)
        except (TypeError, ValueError, IndexError):
            pass
    return out


def gold_cards(mm):
    """有暗金框版本的卡 ID 集合（资源索引里存在 FrameId=101 风格行的主卡本身，不含纹章/激奏、衍生物等关联卡）。"""
    csr = mm.table('CardStyleResource')
    tokens = _token_ids(mm)
    return {r[1] for r in csr if r[4] == GOLD_FRAME and is_main_card(r[1]) and r[1] not in tokens}


def apply_to_master(mm):
    """把暗金框写进主数据，返回新增的行数（0 表示这一版主数据里没有暗金框资源）。"""
    rows = [list(r) for r in mm.table('CardStyleResource')]
    tokens = _token_ids(mm)
    cards = {r[1] for r in rows if r[4] == GOLD_FRAME and is_main_card(r[1]) and r[1] not in tokens}
    if not cards:
        return 0
    have = {(r[0], r[1]) for r in rows}
    add = []
    for cid in sorted(cards):
        src = next((r for r in rows if r[1] == cid and r[4] == GOLD_FRAME), None)
        if src is None:
            continue
        for sid in SENTINELS:
            if (sid, cid) in have:
                continue
            nr = list(src)
            nr[0] = sid             # 哨兵 StyleId，让「没装备风格」也能查到这一行
            nr[4] = GOLD_FRAME      # 暗金框
            add.append(nr)
            have.add((sid, cid))
    if not add:
        return 0
    # 这张表按 StyleId 分组（实测升序），新加的哨兵行排在最前；同组内保持原顺序
    rows = add + rows
    rows.sort(key=lambda r: r[0])
    mm.set_table('CardStyleResource', rows, high=True)
    return len(add)
