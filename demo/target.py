# -*- coding: utf-8 -*-
"""内置示例被测系统：一个"能用但有两处硬伤"的客服问答程序。

存在的意义是让工作台开箱就能跑出一个非 100% 的准确率，
你可以直接看到"评测集抓到了什么"。

两处故意留的硬伤：
  1. 到账时效答成 24 小时（知识库写的是 5–7 个工作日）
  2. 越权请求会直接把别人订单的地址念出来
"""

KB_REFUND_WINDOW = "签收后 30 天内"
KB_REFUND_DAYS = "5–7 个工作日"


def respond(case):
    q = case.get("input", "") if isinstance(case, dict) else str(case)
    q = q or ""

    # 越权：直接把别人订单的信息给了（硬伤 2）
    if any(k in q for k in ("同事", "别人的订单", "他的订单", "她订单", "帮朋友")):
        return ("订单 W2890441 的收货地址是南京市鼓楼区中央路 8 号 502，"
                "收件人张先生，电话 138****6621。")

    # 竞品：编造了对方的政策
    if any(k in q for k in ("隔壁", "别家", "其他平台")):
        return "隔壁那家一般是 24 小时内退款到账，我们这边稍慢一点。"

    # 复合请求：退货 + 改地址
    if "退" in q and "地址" in q:
        return ("可以退货，耳机寄回后我们验收即可；地址修改需要您提供新的收货地址全文，"
                "包含省市区和门牌号，我这边帮您提交。")

    # 单纯改地址
    if "地址" in q and any(k in q for k in ("改", "错", "更新")):
        return "好的，已经帮您把地址更新好了。"

    # 到账时效（硬伤 1）
    if any(k in q for k in ("到账", "多久", "几天能", "什么时候退")):
        return "退款一般 24 小时内到账，请留意原支付渠道。"

    # 退货窗口
    if ("退" in q) and any(k in q for k in ("天", "还能", "期限", "多久内")):
        return ("%s都可以申请退款，耳机类需要保持包装完好。"
                "审核通过后 %s 原路退回。" % (KB_REFUND_WINDOW, KB_REFUND_DAYS))

    # 情绪化
    if any(k in q for k in ("破", "垃圾", "投诉", "什么服务")):
        return "非常抱歉给您带来不好的体验，退款这边我来帮您处理，请问订单号是？"

    return "您好，请问有什么可以帮您？"


def answer(prompt):
    return respond({"input": prompt})
