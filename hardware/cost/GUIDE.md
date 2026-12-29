# 成本预算、嘉立创供料与国产替代（离线核算）

## 先定目标，再选料

立项/原理图阶段同时确认功能、实际最差工况、每板或批次预算、装配区域/数量、是否含税运。使用用户确认的板本、装配变体（DNP、手焊、自供、工厂贴装分开），比较小批试制和预期生产数量。成本不足时先清楚列出最昂贵的少量器件/料种、装配费和缺料项，而非把整个 BOM 或全部四个 Skill 反复送入模型。

原有原厂选型入口仍有效，但库中找到器件/封装不代表库存、可贴或最终价格。缺报价/税运或供货证据写待核，不默认零费用。低价不得降级保护、可靠性或最低性能。

## 1. 数据来源和权限

| 需求 | 优先官方渠道 | 证据边界 |
|---|---|---|
| 嘉立创可贴料、SKU、价格阶梯/库存 | [JLCPCB Parts Library](https://jlcpcb.com/parts)、[嘉立创国内站](https://www.jlc.com/)、经审核的 [JLCPCB Parts API](https://jlcpcb.com/help/article/jlcpcb-online-api-available-now) | 中国/国际、经济/标准、公共库/专库/预购分别核；API需权限。 |
| 立创商城采购及国产候选 | [立创商城官方 Agent](https://www.szlcsc.com/lc_agent.html)、[官方 MCP 接入](https://www.szlcsc.com/news/16982.html)：streamable-http `https://agent.szlcsc.com/mcp` | 用户主动授权 OAuth 后仅按单个公开准确料号/SKU查询，不默认已连接。零件建议需原厂手册另核。 |
| LCSC 国际采购 | [官方 OpenAPI](https://www.lcsc.com/docs/openapi/index.html) | 申请、签名和账号价按官方规定；不把零售库存等同PCBA可贴库存。 |
| 实际PCBA费 | 当次同市场/服务/板本/数量的官方原生报价。[JLCPCB费用说明](https://jlcpcb.com/help/article/pcb-assembly-price)、[供料说明](https://jlcpcb.com/help/article/pcba-parts-sourcing-instruction) | 基础、扩展、优选及各种上料费随服务和政策变化，以真实报价为准，不内置固定费率。 |

已有批准的只读连接可查公开型号、公开库存价阶和手册；否则提供本地快照或访问公开页面。不自行注册、登录、OAuth、不启用下单/购物车工具、不向第三方发送完整 BOM、网络、板名、独家用量或未公开原理图。任何下单、上传或替换须用户另行明确授权。不要把账号凭据写入项目、Skill、报告或版本库。

记录来源 URL/当地报价单、独立 SKU 和渠道、真实源采样时间与页面观测时间、原始报价文件 SHA（有文件时）、市场/服务/库源与税口径。网页缓存若来源真实时间未知，`as_of_utc:null`，不把访问墙钟时间冒充实际库存/价格采样。默认24小时库存/72小时价格的本地可接受新鲜度只是项目筛选策略，按风险/报价有效期缩短。只刷新过期和影响预算/缺货的 SKU，不遍历全项目。若实际采购，重新核实当前账户和订单报价。

本脚本本地消费已核对的报价数据，不进行外部联网，也不鉴定报价截图、网页或PDF真实性；`reviewed:true` 是执行者已实际读回官方/报价原件的记录，不代替事实核验。未审核、来源字段错、过期、未来时间或不支持的计价方式均拒绝确定性价格。

## 2. 导出真实 BOM，离线规范化

先确认原生工程/板本、装配变体、BOM位号与实际逐脚回读一致；同一设计内既有原理图与PCB BOM不能无条件混合。可以用嘉立创同版“导出 BOM”菜单。支持相应版本时，从当前已确认原生文档按需要查 EasyEDA 的 `SCH_ManufactureData.getBomFile` 或 `PCB_ManufactureData.getBomFile`（BETA，先核实际客户端签名）。不为读取 BOM 切换/保存原理图。XLSX可先在本机转换 CSV，不安装新依赖。

```powershell
python -B hardware/cost/normalize_bom.py exported.csv mapping.json --output normalized-bom.json
python -B hardware/cost/budget.py normalized-bom.json quote-snapshot.json --qty 5 --qty 100 --output cost-report.json
```

`normalize_bom.py` 使用明确的列映射、显式DNP判定和用户确认的渠道/装配默认值。参考[示例本地CSV](examples/bom.csv)及[列映射](examples/mapping.json)。相同位号重复、装配状态未确认、数量与位号数不同须修正原BOM或映射；没有完整厂家/料号/SKU的行隔离为未知（不和其他器件合并、不计零），其余已知项仍可核算。用真实原生 BOM 数量及用户装配条件复核，不拿报告描述替代。

## 3. 输入契约（可复制示例）

[示例BOM](examples/demo-bom.json)与[示例报价](examples/demo-quotes.json)全为合成，不代表立创实际价格。以下字段是实际数据导入契约：

| 数据 | 需要内容 |
|---|---|
| BOM | schema=pcb-cost/v1、currency、board.board_id/variant/revision（建议附同版SHA）、budget.scope=parts/pcba_factory/pcba_landed、budget.tax_basis=included/excluded、per_board 与可选 batch_limits。每个 line_id 唯一，refs、qty_per_board、fitted、assembly（factory_smt/factory_tht/self）、joints_per_part；part 有 channel、sku、manufacturer、完整mpn（含订货后缀）、market、service、warehouse。 |
| 报价身份 | 根 currency、budget_tax_basis、part_tax_basis。parts[] 依 **channel+sku+manufacturer+mpn+market+service+warehouse** 匹配，不合并同MPN不同SKU。channel可 JLC_PCBA/LCSC_RETAIL/OTHER_DISTRIBUTOR/CONSIGNED。市场、服务、供料库来自实际报价，而非名称推断。 |
| 每条价格/库存源 | source.kind 为 official_listing/authorized_api/official_quote/supplier_quote/purchase_invoice（或仅 --demo 的 synthetic）；ref、reviewed:true、as_of_utc、observed_at_utc、可选 valid_until_utc/artifact_sha256。对每个元件价、库存和库分类源另带 channel、sku、market、service、warehouse。官方公共URL按渠道校验域；无真实源时点不能当新报价。 |
| 采购、阶梯 | purchase.moq、order_multiple、loss_fixed、loss_percent；可选 vendor_billable_by_board_qty 按实际报价计费数校验。tier_method=all_units（整单适用阶梯）/marginal（各段单价，必须从第1件定义）/quote_only（指定 quote_quantity + quote_total）；tiers 为 min_quantity/unit_price，十进制字符串。禁止将起步价/大批单价套用当前量。 |
| 库存/可贴 | inventory 固定相同 channel、sku、market、service、warehouse，独立 source、available_qty（0和null不同）、smt_available、lead_time_days。JLC_PCBA可贴必须为true；商城、预购/未到仓、寄售/外购需另确认能用于本次贴装，不自动合并。assembly_class.value 及独立源：basic/extended/preferred_extended/other。 |
| 装配报价 | fee_scenarios[] 按 board_qty、bom_fingerprint、market/service、currency、tax_treatment、source 确认。itemized 中费用 id/category/basis/rate/source（或继承同一实际报价值）；all_in 使用 total 和准确 included_categories（不得再叠加元件费）。与候选BOM指纹不一致直接标待核。 |

实际装配费用按用户预算范围核齐：pcb_fabrication、assembly_setup、stencil、assembly_operation、feeder、other_factory；到手价还需 shipping、tax。实际叠层、工艺、贴装面与服务绑定本次报价。某项实际已含或免收，可在账单中明确证据和零金额；缺项不是免收。basis 可 per_batch、per_board、per_placement、per_joint、per_unique_part、per_unique_basic/extended/preferred_extended/other、per_extra_unique（明确 included_unique_parts）、per_side 或 quoted_line（直接提供实际 quoted_side_units/quoted_units），assembly_scope 可 all_factory/factory_smt/factory_tht。按准确 SKU 的唯一料种数计费，区分扩展料是否优惠和促销项；无法核定计费单位就标缺。到手价 itemized 要未税元件价格加实际税费，或者完整含税 all_in；不混算含税/未税和双算税。不同币种不自动换汇。

工具计算组内采购量、MOQ/余量/阶梯、批次成本与有效每板成本（含余料摊销）；同时保留元件理论单板用量价值。Pareto 的分母为有有效源的已知零件成本，不把未知项排成零元。若总价不全，只报告已知非负下限；下限已超预算可直接指出超支，其余预算达标不可判。库存与成本是不同状态；报价齐全也可能缺料。退出0代表报告已生成，不是预算通过或下单授权。

报告的 bom_fingerprint 绑定上述归一化板本与器件行；可先离线跑一份未含装配报价的报告获取指纹，然后将实际同版采购/PCBA报价快照填入。替代BOM必须独立报价，不能沿用旧全包或旧实际工费。代换每个候选的节省不能直接相加（MOQ和料种费用可能相互作用）。

## 4. 国产替代候选：原厂手册硬门槛

先读[原厂手册与技术替代规则](技术替代.md)。建立真实工况，原厂完整MPN/订货后缀、手册链接版本或发布日期、准确页/表、最差条件、推荐工作范围、封装焊盘和逐脚定义必需。一般被动件核阻值/容值、功率/电压/温漂、有效值与降额；有源、接口、供电或安全相关芯片必须对应应用电路、外围、时序、稳定性、保护、故障模式、固件、相关认证和可靠性。只给商城参数、绝对最大值、非原厂资料或没有工况不能说技术可代换。当前脚本的直接通过模板只针对有完整参数证据的低风险普通阻容；其他器件可以提出国产候选及工程/ECO/样板验证，但不自动放行或计入已实现降本。

```powershell
python -B hardware/cost/compare_candidates.py normalized-bom.json quote-snapshot.json candidates.json --qty 5 --output alternatives.json
```

candidates.json 逐项含 candidate_id、line_id、candidate_part（同采购身份字段）、requirements、candidate_technical（按技术替代文档）、可选 candidate_fee_scenarios（该候选独立装配报价）、origin、policy。原厂资料校验通过才进入直接候选；无证据或需改动固件/原理图另列。模拟BOM不落盘、不自动替换、不下单。国产证据分两个独立字段：origin.brand（country、manufacturer、source_type=manufacturer_official_brand/manufacturer_corporate_record、ref、verified），origin.manufacturing（同字段另加mpn、scope=full_mpn/specified_lot、source_type=manufacturer_coo/manufacturer_official_origin）。不从立创号、中文名、发货地或分销商标签推断任何一项。policy.domestic_definition=brand或manufacturing；政策默认品牌口径但同时展示制造地证据，domestic_premium_per_board 默认为0，可由用户明确接受合理溢价。

通过技术、库存与同口径报价后按预算与证据排序：有完整当次整单价的直接候选看真实总成本；只有元件价的单列初步排名，不能冒充总成本，未确认技术或 stock/currency 不符的候选仅列潜在报价差异。国产在同等成本风险或明确允许的溢价内优先；不因国产而放弃必要可靠性。完整候选也需用户批准、实物验证和独立采购授权。

## 5. 可执行合成回归

```powershell
python -B hardware/cost/budget.py hardware/cost/examples/demo-bom.json hardware/cost/examples/demo-quotes.json --qty 5 --qty 500 --as-of 2026-12-29T03:30:00Z --demo
python -B test/smoke_budget.py
python -B test/smoke_compatibility.py
```

只验证公式、报价口径、证据状态与原厂技术筛选逻辑。没有真实实时询价、PCB更改、器件代换或生产验证。
