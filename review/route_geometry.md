# 原生走线几何审查（只读）

输入：嘉立创专业版原生 .epcb2 快照，或只含一份 .epcb2 的 ZIP。CLI 不写回工程、规则、DRC 排除项。安装已有的 Shapely 2.x；依赖原工作台 review/native_board.py 与 simulation/native_dc.py，不需要联网。

    python -B review/route_geometry.py BOARD --uuid PCB_UUID --net VPLUS --output 新报告.json

stdout 为一行摘要，包含 UUID、板 SHA-256、所选网络、铜层、实体计数、覆盖与类别；--output 可选，必须为新 JSON，附全部候选、毫米坐标及对象 ID。退出 0 仅表示筛查完成，非 0 表示不能完成。不要把摘要或零候选用于原生 DRC 签收。默认宽度比 1.5 是人工筛项阈值，不是嘉立创线宽规则；--width-ratio 可改筛查阈值，不会改规则。

- 先按同网同层及坐标建立 LINE 端点图，另外检查端点接在另一段中部。分开报告真正两段相接与分支。记录重复/零长线、内角≤91°、过孔钻孔与可识别平面焊盘保守内接区相交的投影。投影不能当作确定跨层碰撞；没有候选也不能排除漏检。
- 对线宽变化，比较细线整段按粗线宽度形成的带状区域，并跨入粗线一段。整带在同网、同层、显式实心铜 FILL 中才记 whole_span_explicit_fill，仍保留记录。只有中心点或部分带被盖住记 partial_fill_review；落在同网同层保守焊盘区记 pad_entry_review；分支单列。没有几何支持只叫 unexplained_neck_review，不是已证实电流瓶颈。
- POURED 成品铜区（含 ARC、负片及孔洞）没有做布尔重建，绝不把 POUR 边界当导体。FILL 仅支持单直线闭环，无法识别的焊盘、钻孔、曲线或缺失铜面不能用来证明通过。缺省不做材料、电流、温升、EMI、厚铜/铜箔蚀刻分析。高电流节点应结合负载、真实铜层和原生 CAM / DRC。未核实插接、回流、宽度规则或末端连续性不可放行。
- 结果不覆盖 ARC 导体、不同线段中部交叉、部分重合线段的完整判断，不替代原 review/track_contacts.py。覆盖率先看 pad_unmodelled / pad_ambiguous / drilled_pad_excluded、explicit_fills、铜层；需要完整焊盘/铺铜时转原生和 CAM 核对。CLI 只输摘要供模型读取，按需查单网的完整 JSON，勿重复解析同一板。
