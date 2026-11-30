# Quant.ai 研究资料索引

本次复核日期为 2026 年 11 月 22 日。每条把作者或机构的观察与 Quant.ai 的应用分开列出。论文标明实际阅读范围，部分仅核对作者摘要。未标原始年份的机构资料按本次读取版本记录。

以 DOI、稳定来源标识及规范化标题检查重复。各主题包括 25 份，合计 100 份。相同时段和相同资金的策略比较另见[项目主计划](../../docs/alpha_research_priorities_20260913.md)。

## 公司新闻、财报与金融情绪

[本组逐条核验记录](source_receipts/financial_text.json)

**01. All the News That's Fit to Reprint: Do Investors React to Stale Information?**
Paul C. Tetlock · 2011 · 作者摘要  
作者按同一公司前十篇报道与新稿的文本相似度度量陈旧程度。旧闻的即日价格反应较小，发生反应后，次周反转在个人投资者交易较活跃的股票中更明显。  
**项目应用**　在公司与时间都匹配后，为事件增加与此前公告或报道的相似度。转载次数可单列，避免把更新标题再次视作独立催化。 [原始资料](https://business.columbia.edu/faculty/research/all-news-thats-fit-reprint-do-investors-react-stale-information)

**02. More Than Words: Quantifying Language to Measure Firms’ Fundamentals**
Paul C. Tetlock, Maytal Saar-Tsechansky, Sofus Macskassy · 2008 · 作者论文首页摘要  
公司新闻中负面词的比例与后续较弱的会计盈利有关，信息聚焦公司基本面的报道关系更强。价格对负面信息出现短暂反应不足。  
**项目应用**　将业绩和经营事实与评论分层核对；分别统计同名公司、同一主题的收益增量和生效时段。 [原始资料](https://business.columbia.edu/sites/default/files-efs/pubfiles/3096/More_Than_Words_tetlock.pdf)

**03. Giving Content to Investor Sentiment: The Role of Media in the Stock Market**
Paul C. Tetlock · 2007 · 作者摘要  
对《华尔街日报》日度市场专栏的研究发现，悲观程度较高后市场先承压再反转；悲观程度处于任一极端时，成交量较高。  
**项目应用**　大盘语气适合作市场背景，给个股分配方向前需有该公司的明确证据；对顺势和反转分别评估。 [原始资料](https://onlinelibrary.wiley.com/doi/10.1111/j.1540-6261.2007.01232.x)

**04. The Causal Impact of Media in Financial Markets**
Joseph E. Engelberg, Christopher A. Parsons · 2011 · 作者2009年会议稿首页摘要，正式发表于2011年  
用美国19个地区的地方媒体覆盖和当地投资者交易比较同一家公司财报。报道时间不同，交易反应也随之变化；影响传播的极端天气下，该关联消失。  
**项目应用**　记录源发布时间、项目第一次实际收到的时刻和推理完成时间，分别评估真实可用时钟与研究代理时钟。 [原始资料](https://conference.nber.org/confer/2009/BEF09/Engelberg_Parsons.pdf)

**05. Which News Moves Stock Prices? A Textual Analysis**
Jacob Boudoukh, Ronen Feldman, Shimon Kogan, Matthew Richardson · 2013 · 作者工作论文摘要  
用事件类型和语气识别真正相关的公司新闻后，极端波动在有可识别新闻的日子更易延续，未识别到新闻的日子更易反转。研究关注日频层面。  
**项目应用**　比较公司事件确认、单纯价格确认与覆盖未知三组。仅在数据源覆盖可核验时才把一个时段记为没有相关报道。 [原始资料](https://www.nber.org/papers/w18725)

**06. Predicting Returns With Text Data**
Zheng Tracy Ke, Bryan T. Kelly, Dacheng Xiu · 2019 · 作者工作论文摘要  
作者从道琼斯新闻线筛选与收益有预测关系的词，再估计词权重并汇总到文章层面，得到专门针对收益预测的监督分数。  
**项目应用**　在训练时期估计价格反应标签与文本关系，保留仅用FinBERT语气作基线；严格按后续日期、相同收益期限评价。 [原始资料](https://www.nber.org/papers/w26186)

**07. Investor Inattention, Firm Reaction, and Friday Earnings Announcements**
Stefano DellaVigna, Joshua Pollet · 2005 · 作者工作论文摘要  
财报周五公布时，即时反应较弱、延迟反应占比较高；周五报告利空业绩意外的概率也较高。日期与消息构成会同时变化。  
**项目应用**　盘前、盘中、盘后及星期信息应当随事件存档。检验周几效应时同时控制利好利空的构成。 [原始资料](https://www.nber.org/papers/w11683)

**08. Lazy Prices**
Lauren Cohen, Christopher Malloy, Quoc Nguyen · 2018 · 作者工作论文摘要  
1995–2014年美国定期申报中，风险因素、管理层和诉讼章节的改写与后续经营识别及收益有关。作者发现信息常在之后的新闻或财报披露时才逐步反映。  
**项目应用**　公司申报可标识本期相对上期的新增内容。该研究的收益周期较长，需单独验证可交易的日内窗口。 [原始资料](https://www.nber.org/papers/w25084)

**09. What Triggers Stock Market Jumps?**
Scott R. Baker, Nicholas Bloom, Steven J. Davis, Marco C. Sammon · 2021 · 作者工作论文摘要  
作者使用次日报纸回顾19国八千余次市场大幅跳动的原因与清晰度，发现货币政策和政府支出对上涨跳动的解释占比较高。  
**项目应用**　可把次日报道用作波动解释的事后评价材料；盘中信号只使用当时已经收到的文章版本。 [原始资料](https://www.nber.org/papers/w28687)

**10. Business News and Business Cycles**
Leland Bybee, Bryan T. Kelly, Asaf Manela, Dacheng Xiu · 2021 · 作者工作论文摘要  
作者用约80万篇商业新闻估计各主题获得的注意力并构建宏观指标；主题占比与经济活动及市场整体回报有关。  
**项目应用**　市场和行业主题热度应与公司专属新闻并列，尤其在三只股票因同一宏观消息同时移动时避免重复归因。 [原始资料](https://www.nber.org/papers/w29344)

**11. What Hundreds of Economic News Events Say About Belief Overreaction in the Stock Market**
Francesco Bianchi, Sydney C. Ludvigson, Sai Ma · 2024 · 作者工作论文摘要  
将结构估计与机器学习结合研究数百个经济消息事件。多种基础冲击混合后，市场整体对公告可能反应不足，即使投资者对单个冲击过度反应。  
**项目应用**　含有财报、指引和宏观消息等多种信息的标题应保留冲突或方向未定状态，另行评估其价格反应。 [原始资料](https://www.nber.org/papers/w32301)

**12. The Stock Market's Reaction to Unemployment News: Why Bad News is Usually Good for Stocks**
John H. Boyd, Ravi Jagannathan, Jian Hu · 2001 · 作者工作论文摘要  
美国失业率走高在经济扩张期往往伴随股价上涨，在收缩期则相反。利率预期与企业盈利预期两种效应的相对作用会变化。  
**项目应用**　给宏观数据单列事件类型，观察个股相对指数的实际反应以判断是否另有公司特定信息。 [原始资料](https://www.nber.org/papers/w8092)

**13. Policy News and Stock Market Volatility**
Scott R. Baker, Nicholas Bloom, Steven J. Davis, Kyle J. Kost · 2019 · 作者工作论文摘要  
作者从报纸建立日、月两种股票市场波动指标和约40种分类指标；总体指标与VIX、标普500波动同动，政策来源及公司暴露各异。  
**项目应用**　把宏观风险主题作为波动背景变量验证，单独评估方向与波动预测，防止将风险升高直接解释为做空。 [原始资料](https://www.nber.org/papers/w25720)

**14. Time Variation in Asset Price Responses to Macro Announcements**
Linda S. Goldberg, Christian Grisse · 2013 · 作者工作论文摘要  
2000–2011年的高频数据表明，经济公告对收益率曲线和汇率的影响随政策利率和风险状态变化；高风险时政府债收益率对好消息的反应较小。  
**项目应用**　股票研究可按波动环境比较消息反应强度。原样本是债券和外汇，需另做个股验证。 [原始资料](https://www.nber.org/papers/w19523)

**15. FinEntity: Entity-level Sentiment Classification for Financial Texts**
Yixuan Tang, Yi Yang, Allen Huang, Andy Tam, Justin Tang · 2023 · 作者摘要  
FinEntity定位新闻中的金融实体跨度并为每个实体标注正中负方向，比较BERT、FinBERT及对话模型在实体层面的表现。  
**项目应用**　对照公司级子句打分和整条新闻打分，保存主体跨度、公司名和无法判断的原因，抽检错配率。 [原始资料](https://aclanthology.org/2023.emnlp-main.956/)

**16. SEntFiN 1.0: Entity-Aware Sentiment Analysis for Financial News**
Ankur Sinha, Satishwar Kedas, Rishu Kumar, Pekka Malo · 2022 · 期刊论文的作者arXiv存档摘要，存档于2023年  
SEntFiN中的10,753条人工标注标题有2,847条包含多个实体，不同实体经常得到相反方向。作者还整理了公司在新闻中的多种写法。  
**项目应用**　在并购、竞争对手和供应链新闻中逐公司判别角色；多公司标题没有可识别主体子句时，允许放弃方向判断。 [原始资料](https://arxiv.org/abs/2305.12257)

**17. Design and Evaluation of SentiEcon: a fine-grained Economic/Financial Sentiment Lexicon from a Corpus of Business News**
Antonio Moreno-Ortiz, Javier Fernández-Cruz, Chantal Pérez-Hernández · 2020 · 作者摘要  
SentiEcon从商业新闻整理6,470个有方向和强度标签的词或短语，在作者筛选的句子分类数据上，加入专用词典改善了通用词典表现。  
**项目应用**　加入简单、可追溯的金融词典基线，分开核对普通词义与证券语境分歧最大的表达。 [原始资料](https://aclanthology.org/2020.lrec-1.623/)

**18. FinQA: A Dataset of Numerical Reasoning over Financial Data**
Zhiyu Chen, Wenhu Chen, Charese Smiley, Sameena Shah, Iana Borova, Dylan Langdon, Reema Moussa, Matt Beane, Ting-Hao Huang, Bryan R. Routledge, William Yang Wang · 2021 · 作者摘要  
FinQA用金融专家编写的报告问答和可复核的运算步骤评估数值推理。作者发现当时的预训练模型在多步运算上明显落后于专家。  
**项目应用**　财报惊喜应留存实际值、对照口径、单位和计算过程。数字冲突或缺少比较基准时记录未定。 [原始资料](https://aclanthology.org/2021.emnlp-main.300/)

**19. From Stock Prediction to Financial Relevance: Repurposing Attention Weights to Assess News Relevance Without Manual Annotations**
Luciano Del Corro, Johannes Hoffart · 2021 · 作者摘要  
作者重用股市预测网络的注意力权重，为约150万条标题与四个美国股指的金融相关性排序；排序与最初预测模型的准确率正相关。  
**项目应用**　价格弱标签可用于优先排列待人审的材料，独立核对公司相关性和时间先后，防止以单一价格标签循环验证。 [原始资料](https://aclanthology.org/2021.econlp-1.6/)

**20. What You Say and How You Say It Matters: Predicting Stock Volatility Using Verbal and Vocal Cues**
Yu Qin, Yi Yang · 2019 · 作者摘要  
在标普500公司电话会中，合用管理层发言文字和声音特征能降低股票波动预测误差，胜过单一表达渠道。  
**项目应用**　将波动与方向设为不同预测目标。本研究只有标题时，应明确遗漏了完整讲话和声学信息。 [原始资料](https://aclanthology.org/P19-1038/)

**21. A Semiparametric Gaussian Copula Regression Model for Predicting Financial Risks from Earnings Calls**
William Yang Wang, Zhenhao Hua · 2014 · 作者论文首页摘要  
作者从财报电话会文本预测随后一周的股价波动，用半参数高斯copula建模词语特征之间的相关性，在三组数据上优于所比较的基线。  
**项目应用**　加入文本风险分数时，以未来波动而非涨跌作独立评价，并区分一周标签与日内持仓期限。 [原始资料](https://aclanthology.org/P14-1109.pdf)

**22. FAST: Financial News and Tweet Based Time Aware Network for Stock Trading**
Ramit Sawhney, Arnav Wadhwa, Shivam Agarwal, Rajiv Shah · 2021 · 作者摘要  
FAST显式利用新闻与社交文本不规则的发布时间，按预期收益给股票排序；作者在两种文本基准上做了交易模拟与去除特征的对照。  
**项目应用**　记录中间打分、排序候选和实际持仓；在相同持股数与成本约束下检验时序文本是否能改善排序。 [原始资料](https://aclanthology.org/2021.eacl-main.185/)

**23. Stock Movement Prediction from Tweets and Historical Prices**
Yumo Xu, Shay B. Cohen · 2018 · 作者摘要  
作者用随时间变化的潜变量联合建模推文与历史价格，在其构造的股票方向分类数据上取得较好的样本表现。  
**项目应用**　将价格单独、文本单独和两者联合三项实验放到相同时间划分，同时报告分类与账户净收益。 [原始资料](https://aclanthology.org/P18-1183/)

**24. Deep Attentive Learning for Stock Movement Prediction From Social Media Text and Company Correlations**
Ramit Sawhney, Shivam Agarwal, Arnav Wadhwa, Rajiv Shah · 2020 · 作者摘要  
研究在标普500样本和英语推文上，联合建模价格时序、社交媒体与企业间关系，利用图网络处理股票之间的依赖。  
**项目应用**　检验富途或资讯的跨公司传播要控制关联股共振。按共享事件或日期成组切分，以减少同一条消息跨股泄漏。 [原始资料](https://aclanthology.org/2020.emnlp-main.676/)

**25. FinBen: A Holistic Financial Benchmark for Large Language Models**
Qianqian Xie, Weiguang Han, Zhengyu Chen, Ruoyu Xiang, Xiao Zhang, Yueru He, Mengxi Xiao, Dong Li, Yongfu Dai, Duanyu Feng, Yijing Xu, Haoqiang Kang, Ziyan Kuang, Chenhan Yuan, Kailai Yang, Zheheng Luo, Tianlin Zhang, Zhiwei Liu, Guojun Xiong, Zhiyang Deng, Yuechen Jiang, Zhiyuan Yao, Haohang Li, Yangyang Yu, Gang Hu, Jiajia Huang, Xiao-Yang Liu, Alejandro Lopez-Lira, Benyou Wang, Yanzhao Lai, Hao Wang, Min Peng, Sophia Ananiadou, Jimin Huang · 2024 · 作者摘要  
FinBen覆盖36个数据集、24项任务。作者对15种模型的结果显示，信息抽取能力和复杂推理、预测能力的表现差异很大。  
**项目应用**　对610分别考核公司识别、文本立场、市场反应和含成本交易结果，每项保留自己的分母和失败样本。 [原始资料](https://arxiv.org/abs/2402.12659)

## 日内走势、成交活跃度与波动

[本组逐条核验记录](source_receipts/intraday_markets.json)

**26. Bad News Travels Slowly: Size, Analyst Coverage and the Profitability of Momentum Strategies**
Harrison Hong; Terence Lim; Jeremy C. Stein · 1998 · NBER工作论文发布页的作者摘要  
作者检验公司信息逐步扩散的中期动量解释。忽略最小且交易困难的股票后，动量利润随公司规模增大而衰减；同规模下，较少分析师覆盖的历史输家表现出更明显的关系。  
**项目应用**　单列新闻覆盖密度和原持仓多空方向；这项中期研究不足以判断 NVDA、TSLA 盘中应在第几分钟加仓。 [原始资料](https://www.nber.org/papers/w6553)

**27. The Cross-Section of Volatility and Expected Returns**
Andrew Ang; Robert J. Hodrick; Yuhang Xing; Xiaoyan Zhang · 2004 · NBER工作论文发布页的作者摘要  
作者发现，相对传统市场、规模和价值因子的特质波动率很高的股票在样本中后续平均回报较低；高总波动风险敏感度的股票也有较低平均回报。  
**项目应用**　将高波动与高预期收益分别估计。仅凭股票比SPY多动一个百分点增加仓位时，需要留存平常的特质波动尺度。 [原始资料](https://www.nber.org/papers/w10852)

**28. The Joint Dynamics of Liquidity, Returns, and Volatility across Small and Large Firms**
Tarun Chordia; Asani Sarkar; Avanidhar Subrahmanyam · 2005 · 纽约联储研究报告的作者摘要  
纽约联储作者对超过三千个交易日的NYSE大小市值组合建模。大盘股价差较宽时，大小盘间领先滞后更强，大盘股订单流能预测小盘股后续成交价及中间价收益。  
**项目应用**　相对SPY的变化可能包含流动性从其他股票传导的部分；比较ETF和同行时保留当时价差与股票规模的差异。 [原始资料](https://www.newyorkfed.org/research/staff_reports/sr207.html)

**29. A tug of war: Overnight versus intraday expected returns**
Dong Lou; Christopher Polk; Spyros Skouras · 2019 · 作者机构或论文托管页的作者摘要  
隔夜与日间收益成分各自具有延续性，跨时段则出现相反关系。作者检验的14类策略中，许多策略的盈利集中在一个时段，另一个时段常呈相反符号。  
**项目应用**　将前收至开盘的跳空与入场后的盘中收益分别入账。15:55平仓的账户不能把隔夜动量收益算给当天信号。 [原始资料](https://researchportal.hkust.edu.hk/en/publications/a-tug-of-war-overnight-versus-intraday-expected-returns/)

**30. Intraday periodicity and volatility persistence in financial markets**
Torben G. Andersen; Tim Bollerslev · 1997 · 作者高校副本PDF首页摘要和引言首段（扫描件识读）  
外汇和股票的高频波动随交易时段系统变化。作者显式建模日内周期后，才能辨认市场内和市场间的波动持续性。  
**项目应用**　强弱阈值应与同股同钟点的过去分布作对照；只能用交易前已有的样本估计。论文没有给出适合本策略的百分点门槛。 [原始资料](https://doi.org/10.1016/s0927-5398(97)00004-2)

**31. Cross-Sectional Dispersion of Risk in Trading Time**
Torben G. Andersen; Martin Thyrsgaard; Viktor Todorov · 2019 · NBER工作论文发布页的作者摘要  
标普500成分股的市场贝塔横截面离散度在开盘时较高，随后下降，收盘时低于开盘的一半；宏观公告日的形状也会变化。  
**项目应用**　直接减去SPY收益默认市场敞口系数为1。可检验历史同期估计的贝塔残差，并报告开盘窗口的估计不确定性。 [原始资料](https://www.nber.org/papers/w26329)

**32. Emergence of statistically validated financial intraday lead-lag relationships**
Curme, Chester; Tumminello, Michele; Mantegna, Rosario N.; Stanley, H. Eugene; Kenett, Dror Y. · 2014 · 作者机构或论文托管页的作者摘要  
比较2002–03与2011–12两段高频成交数据，作者在对全部股票配对作多重检验后仍发现领先滞后关系；识别出的联系数量依赖取样频率。  
**项目应用**　若扩展到用同行领先预测目标股，应先登记配对与频率，并按全部候选数评估误报。仅用相关网络无法计算可实现净收益。 [原始资料](https://arxiv.org/abs/1401.0462)

**33. High Frequency Lead/lag Relationships - Empirical facts**
Huth, Nicolas; Abergel, Frédéric · 2011 · 作者机构或论文托管页的作者摘要  
逐笔数据中流动性较高的资产往往领先，关系随日内时段和公告变化。样本对下一次中间价变化有预测力，但简单市价单交易被价差吞没。  
**项目应用**　评估基准股或ETF领先信号时，分别记录中间价方向、下一可成交价格和费用；不能按同时发生的中间价成交。 [原始资料](https://arxiv.org/abs/1111.7103)

**34. Dynamic Volume-Return Relation of Individual Stocks**
Guillermo Llorente; Roni Michaely; Gideon Saar; Jiang Wang · 2001 · NBER工作论文发布页的作者摘要  
在NYSE及AMEX个股日频数据中，成交量与收益自相关的关系因股票而异。作者模型将风险分担产生的反转和信息交易产生的延续区分开。  
**项目应用**　异常成交只作为活动指标。公司消息、个股自身方向和基准相对走势分别记录，以便比较有无信息事件的突破。 [原始资料](https://www.nber.org/papers/w8312)

**35. Trading Volume and Serial Correlation in Stock Returns**
John Y. Campbell; Sanford J. Grossman; Jiang Wang · 1992 · NBER工作论文发布页的作者摘要  
股票指数日收益的序列相关性随成交量上升而下降。作者用做市商承接流动性交易压力解释高量下跌后预期收益可能回升。  
**项目应用**　把放量下跌继续空与放量下跌后的反弹分别验证。日频指数结果不能直接转成三股五分钟做空规则。 [原始资料](https://www.nber.org/papers/w4193)

**36. The High‐Volume Return Premium**
Simon Gervais; Ron Kaniel; Dan H. Mingelgrin · 2001 · 出版商向Crossref登记的作者摘要  
日或周成交量异常高的股票，随后一月平均较强；异常低的股票随后较弱。作者认为交易活跃提高了能见度和后续需求。  
**项目应用**　当日相对成交额可作观察项。其原始期限是随后一个月，不能据此认定当日突破会延续到收盘。 [原始资料](https://doi.org/10.1111/0022-1082.00349)

**37. Price Momentum and Trading Volume**
Charles M.C. Lee; Bhaskaran Swaminathan · 2000 · 出版商向Crossref登记的作者摘要  
历史换手率与中期动量的幅度、持续性有关，高换手赢家和低换手输家的长期反转更快。  
**项目应用**　分开持久的高换手属性与开盘突然放量，避免把月年尺度的证券差异当成今天的新信息。 [原始资料](https://doi.org/10.1111/0022-1082.00280)

**38. Do Industries Explain Momentum?**
Tobias J. Moskowitz; Mark Grinblatt · 1999 · 出版商向Crossref登记的作者摘要  
控制行业动量后，作者样本中个股赢家输家组合的动量利润明显下降。直接交易行业层面的动量仍有预测力。  
**项目应用**　NVDA、SNDK共同受半导体板块影响，可补充同期行业ETF相对收益，与只减SPY的信号对照。行业动量原研究并非日内执行验证。 [原始资料](https://doi.org/10.1111/0022-1082.00146)

**39. Reversals and the Returns to Liquidity Provision**
Wei Dai; Mamdouh Medhat; Robert Novy-Marx; Savina Rizova · 2023 · NBER工作论文发布页的作者摘要  
短期反转有不同时间尺度：高波动伴随较快且初始更强的反转，低换手则伴随更持久、最终幅度更大的反转。  
**项目应用**　核对哪些亏损反弹来自短暂流动性冲击；把波动与换手分别分组，并把未改变持仓的同期结果作为基准。 [原始资料](https://www.nber.org/papers/w30917)

**40. When are Contrarian Profits Due to Stock Market Overreaction?**
Andrew W. Lo; A. Craig MacKinlay · 1989 · NBER工作论文发布页的作者摘要  
反向组合即使在每只股票自身收益没有序列相关时也可能赚钱。股票间的交叉自协方差和领先滞后能产生组合层面的反转收益。  
**项目应用**　解释减仓效果时把个股后续走势与同期市场、同业走势拆分，避免用组合获利来断定个股发生了过度反应。 [原始资料](https://www.nber.org/papers/w2977)

**41. Two-Sided Markets and Intertemporal Trade Clustering: Insights into Trading Motives**
Asani Sarkar; Robert A. Schwartz · 2006 · 纽约联储研究报告的作者摘要  
在NYSE和Nasdaq，有无新闻以及不同时段都可观察到买方和卖方主动成交同时聚集。控制订单失衡等变量后，双边聚集与波动升高和交易成本降低同时相关。  
**项目应用**　放量可以成为确认参与度的门槛，方向仍应来自已闭合价格或公司证据。成交活跃本身无法识别单边知情买盘。 [原始资料](https://www.newyorkfed.org/research/staff_reports/sr246.html)

**42. Variance‐ratio Statistics and High‐frequency Data: Testing for Changes in Intraday Volatility Patterns**
Torben G. Andersen; Tim Bollerslev; Ashish Das · 2001 · 出版商向Crossref登记的作者摘要  
作者针对高频波动结构构造稳健检验。在东京取消午间外汇交易限制的案例中，常规方差比与一个异常值曾让变动看起来更普遍，重新检验后只在午间区间能辨认变化。  
**项目应用**　用于集中仓位的同钟历史样本很短，宜对个别极端日的影响作检查；外汇交易制度案例只支持测量方法。 [原始资料](https://doi.org/10.1111/0022-1082.00326)

**43. Predicting Volatility: Getting the Most out of Return Data Sampled at Different Frequencies**
Eric Ghysels; Pedro Santa-Clara; Rossen Valkanov · 2004 · NBER工作论文发布页的作者摘要  
用股票数据比较多种波动指标和取样频率时，五分钟绝对收益构造的日度已实现幂表现好；直接塞入所有五分钟数据未进一步改善预测。  
**项目应用**　构造风险尺度先尝试只用历史完整交易日的简单汇总；新增盘中参数需要单独证明有增量。 [原始资料](https://www.nber.org/papers/w10914)

**44. Real-Time Price Discovery in Stock, Bond and Foreign Exchange Markets**
Torben G. Andersen; Tim Bollerslev; Francis X. Diebold; Clara Vega · 2005 · NBER工作论文发布页的作者摘要  
美国、德国、英国的高频期货收益会在美国宏观意外消息附近跳动。样本中同类坏消息对股市的反应可随扩张和衰退状态改变。  
**项目应用**　将已知宏观发布时间和公司事件分开记账，比较同一时刻的市场反应；宏观共振容易被误认为公司新闻的方向。 [原始资料](https://www.nber.org/papers/w11312)

**45. Do ETFs Increase Volatility?**
Itzhak Ben-David; Francesco Franzoni; Rabih Moussawi · 2014 · NBER工作论文发布页的作者摘要  
利用ETF持股比例的机械变化，作者发现更高ETF持有与标的股票更强日内及日度波动有关，并提供套利交易与换手增加的证据。  
**项目应用**　个股放量或随指数急动时应保留行业、基准同步变化的记录。ETF关系本身不足以证明某家公司有新的独立信息。 [原始资料](https://www.nber.org/papers/w20071)

**46. The Pre-FOMC Announcement Drift**
David O. Lucca; Emanuel Moench · 2011 · 作者机构或论文托管页的作者摘要  
纽约联储作者在其历史样本中发现计划内FOMC决议公布之前，美股已有较大的平均超额收益；并非所有美国宏观公告都有相同结果。  
**项目应用**　记录美联储预定决议日和公告前后窗口，评估公司信号是否承担了宏观风险。经验来自该报告的历史区间。 [原始资料](https://www.newyorkfed.org/research/staff_reports/sr512.html)

**47. The Overnight Drift**
Nina Boyarchenko; Lars C. Larsen; Paul Whelan · 2020 · 作者机构或论文托管页的作者摘要  
纽约联储作者在样本中发现美股隔夜收益集中在欧洲市场开盘附近，并与前一美股收盘时的订单失衡相关。抛售后隔夜反转强于上涨后的反转。  
**项目应用**　对前收至今开产生的跳空单独分类，日内空仓策略只能在盘中交易自己实际获得的部分。 [原始资料](https://www.newyorkfed.org/research/staff_reports/sr917)

**48. When do stop-loss rules stop losses?**
Kathryn M. Kaminski; Andrew W. Lo · 2014 · MIT机构库作者摘要与期刊引文；年份取期刊版  
以日频指数期货买入持有为对照，作者研究累计亏损后降低敞口的规则；在较低取样频率下，部分止损政策兼有降低波动和提高期望回报的结果。  
**项目应用**　以原持仓为对照测量退出价值，并报告继续持有后重回盈利的机会损失。该研究没有验证五分钟执行或某个固定金额。 [原始资料](https://dspace.mit.edu/entities/publication/bb69ca4b-0cdc-487f-831d-63b2e84fafee)

**49. The 52‐Week High and Momentum Investing**
THOMAS J. GEORGE; CHUAN‐YANG HWANG · 2004 · 出版商向Crossref登记的作者摘要  
作者发现距离52周高点的远近比过去的个股或行业收益更能解释样本中的部分中期动量；以该指标预测的收益没有表现出相同长期反转。  
**项目应用**　历史高点可作为长期背景分组。计算时使用截至昨日的高点，另行检验它是否改善十五分钟开盘区间的判断。 [原始资料](https://doi.org/10.1111/j.1540-6261.2004.00695.x)

**50. End-of-Day Reversal**
Guido Baltussen; Zhi Da; Amar Soebhag · 2026 · 作者高校工作论文PDF首页摘要（2026年9月版本）  
作者发现个股当日横截面弱势者在收盘前最后30分钟受到向上的价格压力，形成尾盘反转，并讨论散户逢低买入及空头风险管理。该结果与市场指数的日内延续可同时存在。  
**项目应用**　若扩大到尾盘交易，分别核算个股和市场的方向，特别记录做空当日弱势股后回补的损益。这里只读到作者工作论文版本。 [原始资料](https://academicweb.nd.edu/~zda/EOD.pdf)

## 回测验证、预测评价与风险

[本组逐条核验记录](source_receipts/validation_risk.json)

**51. A Reality Check for Data Snooping**
Halbert White · 2000 · 原论文／工作论文开头的作者摘要或方法说明  
反复从同一组时间序列选规格会夸大赢家表现。作者把整组选过的模型与同一个基准比较，检验赢家是否具有额外预测能力。  
**项目应用**　保存并披露每个候选的日净盈亏，审查最佳结果时把该轮全部试验计入比较范围。 [原始资料](https://doi.org/10.1111/1468-0262.00152)

**52. A Test for Superior Predictive Ability**
Peter Reinhard Hansen · 2005 · 作者工作论文摘要，SSRN 向 Crossref 登记  
SPA 检验把候选与基准的表现差异标准化，并以样本构造零假设分布。模拟中加入大量表现很差的候选，对该检验的影响小于传统 Reality Check。  
**项目应用**　若比较多种仓位门槛，先确定候选家族和日损失函数，再判断是否有任何一项优于现行策略。 [原始资料](https://doi.org/10.1198/073500105000000063)

**53. Data‐Snooping, Technical Trading Rule Performance, and the Bootstrap**
Ryan Sullivan, Allan Timmermann, Halbert White · 1999 · 出版方向 Crossref 登记的作者摘要  
研究将道琼斯工业平均指数约百年的日度技术规则放回整个候选集合，并用自助法计入挑选交易规则产生的偏差。  
**项目应用**　开盘突破、时段过滤和情绪减仓共用历史数据；记录一并尝试的规则和失败版本，便于解释赢家的胜率。 [原始资料](https://doi.org/10.1111/0022-1082.00163)

**54. The Stationary Bootstrap**
Dimitris N. Politis, Joseph P. Romano · 1994 · 原始工作论文第 4–6 页 OCR 对照期刊作者摘要  
平稳自助法用随机长度的连续区块重采样，其中几何分布控制块长。该方法面向有弱依赖的平稳序列。  
**项目应用**　同日两种策略的损益差一起抽样，保留连续日期。使用固定五日区块时，应如实标为固定块自助法。 [原始资料](https://doi.org/10.1080/01621459.1994.10476870)

**55. The Jackknife and the Bootstrap for General Stationary Observations**
Hans Rudolf Künsch · 1989 · 出版方向 Crossref 登记的作者摘要  
作者用删去连续区块与有放回抽取区块两种方法估计平稳序列的标准误，并给出随样本长度增长的块长条件。  
**项目应用**　将连续交易日作为重采样单位，并报告所用块长，因为只有少数事件日时，区间可能非常宽。 [原始资料](https://doi.org/10.1214/aos/1176347265)

**56. Comparing Predictive Accuracy**
Francis X. Diebold, Roberto S. Mariano · 1995 · 原始工作论文首页与摘要（扫描件 OCR）  
研究比较两种预测的误差损失差，框架允许非对称损失和误差相关。两个模型预测可以在同一日期直接配对。  
**项目应用**　优先报告同期、同本金的日净收益差和尾部天数。若另做价格预测精度检验，须先写清误差损失函数。 [原始资料](https://doi.org/10.1080/07350015.1995.10524599)

**57. Tests of Conditional Predictive Ability**
Raffaella Giacomini, Halbert White · 2006 · 作者所属高校工作论文库提交至 RePEc 的摘要  
作者区分了平均哪种预测更准，以及给定决策时已知信息哪种预测更准，并研究了估计误差对样本外比较的影响。  
**项目应用**　按开盘时已知成交量、消息覆盖等预设状态分组评价，不能用收盘后才知道的涨跌来选择当天使用的模型。 [原始资料](https://doi.org/10.1111/j.1468-0262.2006.00718.x)

**58. The Model Confidence Set**
Peter Reinhard Hansen, Asger Lunde, James M. Nason · 2011 · 原论文／工作论文开头的作者摘要或方法说明  
模型置信集可以保留多个表现难以区分的模型；样本信息不足时，集内候选可能很多。  
**项目应用**　若多种集中仓位的差异很小，报告仍可能等效的候选，避免单凭样本平均收益排名更换默认。 [原始资料](https://doi.org/10.3982/ecta5771)

**59. Approximately normal tests for equal predictive accuracy in nested models**
Todd E. Clark, Kenneth D. West · 2007 · 作者／机构论文页摘要或研究说明  
比较嵌套预测模型时，即使新增变量没有预测力，估计其系数也会给大模型造成额外均方误差。作者为此提出修正。  
**项目应用**　610 加文本相对于量价模型的预测精度属于嵌套比较；该误差修正不能直接替代成交后的净盈亏。 [原始资料](https://doi.org/10.1016/j.jeconom.2006.05.023)

**60. Another look at measures of forecast accuracy**
Rob J. Hyndman, Anne B. Koehler · 2006 · 作者或高校存档摘要  
若序列取零或尺度不同，一些常见预测误差指标会退化。作者建议用相对于朴素预测误差缩放的平均绝对误差做跨序列比较。  
**项目应用**　按股票比较预测质量时可同时列缩放误差与基准分母；账户层继续按实际美元损益统计。 [原始资料](https://doi.org/10.1016/j.ijforecast.2006.03.001)

**61. A note on the validity of cross-validation for evaluating autoregressive time series prediction**
Christoph Bergmeir, Rob J. Hyndman, Bonsoo Koo · 2018 · 作者或高校存档摘要，并核对作者主页刊出版本  
标准 K 折在某些纯自回归预测且误差不相关时可用；论文明确给出了保证这一结论所需的条件。  
**项目应用**　重复新闻、重叠未来收益窗口不满足上述前提时，采用按日期前推和按事件分组的评估。 [原始资料](https://doi.org/10.1016/j.csda.2017.11.003)

**62. Cross‐validation strategies for data with temporal, spatial, hierarchical, or phylogenetic structure**
David R. Roberts, Volker Bahn, Simone Ciuti, Mark S. Boyce, Jane Elith, Gurutzeta Guillera‐Arroita, Severin Hauenstein, José Joaquín Lahoz‐Monfort, Boris Schröder, Wilfried Thuiller, David I. Warton, Brendan Anthony Wintle, Florian Hartig, Carsten F. Dormann · 2017 · 出版方向 Crossref 登记的作者摘要  
研究综述并模拟了具有时间或分组依赖的数据。分块验证可缓解随机拆分的乐观偏差，但错误的分块也会制造额外的外推难度。  
**项目应用**　同一公司同一财报的多篇转载应归在同一组；报告新闻覆盖和股票池变化，解释切分引起的分布差异。 [原始资料](https://doi.org/10.1111/ecog.02881)

**63. Evaluating time series forecasting models: an empirical study on performance estimation methods**
Vítor Cerqueira, Luís Torgo, Igor Mozetič · 2020 · 作者／机构论文页摘要或研究说明  
作者比较了 62 条真实序列和三条合成序列。对于存在非平稳变化的真实序列，保留时间顺序的样本外评估给出的误差估计较准确。  
**项目应用**　分别公布 167、106、65、78 日各窗口结果。后 78 日已被项目多次查看，应另记真正新增日期的前向表现。 [原始资料](https://doi.org/10.1007/s10994-020-05910-7)

**64. The probability of backtest overfitting**
David H. Bailey, Jonathan M. Borwein, Marcos López de Prado, Qiji Jim Zhu · 2016 · 原论文／工作论文开头的作者摘要或方法说明  
论文提出组合对称交叉验证，用样本内赢家在互补区段的表现评估投资回测过拟合的概率。  
**项目应用**　若保存了所有候选的同日收益矩阵，可以研究赢家在互补区间的名次，并单列按时间顺序的前推结果。 [原始资料](https://doi.org/10.21314/jcf.2016.322)

**65. The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest Overfitting, and Non-Normality**
David H. Bailey, Marcos López de Prado · 2014 · 原论文／工作论文开头的作者摘要或方法说明  
折减 Sharpe 比率考虑了多次试验择优和非正态收益两类膨胀来源，强调必须知道试过多少方案。  
**项目应用**　在只有一两个极端赚大钱的日子时，记录收益偏度和全部候选数量；单独一条最优净值曲线不足以估计选优影响。 [原始资料](https://doi.org/10.3905/jpm.2014.40.5.094)

**66. … and the Cross-Section of Expected Returns**
Campbell R. Harvey, Yan Liu, Caroline Zhu · 2016 · 作者／机构论文页摘要或研究说明  
作者将大量横截面因子置于允许相关性的多重检验框架，得到比传统单次检验更高的证据门槛。  
**项目应用**　日内策略的有效独立试验数取决于规则相关性；论文的特定因子门槛不可原封移植到仅三只股票的回放。 [原始资料](https://doi.org/10.1093/rfs/hhv059)

**67. Backtesting Strategies Based on Multiple Signals**
Robert Novy‐Marx · 2015 · 作者／机构论文页摘要或研究说明  
在随机信号中先挑方向、再组合表现最好的若干信号，也能产生显著的历史表现。组合选择本身扩大了搜索空间。  
**项目应用**　固定新闻语气、成交额和相对 SPY 的方向与组合方式后再看收益；若改变组合，就作为新的试验登记。 [原始资料](https://doi.org/10.3386/w21329)

**68. Optimal Versus Naive Diversification: How Inefficient is the 1/ N Portfolio Strategy?**
Victor DeMiguel, Lorenzo Garlappi, Raman Uppal · 2009 · 作者早期报告摘要，另核对期刊作者摘要  
作者将多个估计型组合和等权组合做样本外比较。估计误差抵消了优化带来的收益，复杂组合在多组数据上没有稳定胜出。  
**项目应用**　给动态增加仓位设置简单的固定仓位对照，比较多赚部分是否来自信号择时，还是只来自平均风险规模变化。 [原始资料](https://doi.org/10.1093/rfs/hhm075)

**69. Risk Reduction in Large Portfolios: Why Imposing the Wrong Constraints Helps**
Ravi Jagannathan, Tongshu Ma · 2003 · 作者／机构论文页摘要或研究说明  
在均值方差组合中，限制权重可起到压缩协方差估计误差的作用，因此即使真实最优权重存在负值，约束也可能降低样本外风险。  
**项目应用**　若新规则减少大亏，先核对当日总敞口是否普遍降低。长短仓和借券条件与论文配置问题不同。 [原始资料](https://doi.org/10.1111/1540-6261.00580)

**70. Dynamic Trading with Predictable Returns and Transaction Costs**
Nicolae B. Gârleanu, Lasse Heje Pedersen · 2013 · 作者／机构论文页摘要或研究说明  
在收益可预测且交易有成本的模型中，最优持仓向一个前瞻目标逐步调整；衰减较慢的预测对目标权重更大。作者的实证例子使用商品期货。  
**项目应用**　给快变的盘中新闻校验执行成本和信号寿命，分别回放每次都调仓、部分调仓及不动作的净结果。 [原始资料](https://doi.org/10.1111/jofi.12080)

**71. A well-conditioned estimator for large-dimensional covariance matrices**
Olivier Ledoit, Michael Wolf · 2004 · 作者或高校存档摘要  
作者构造样本协方差与单位矩阵的凸组合，改善高维协方差估计的条件数，并在特定二次损失下给出渐近性质。  
**项目应用**　短样本中计算股票间风险时可加入收缩估计对照；三股策略的实际增益仍须用相同交易账本计算。 [原始资料](https://doi.org/10.1016/s0047-259x(03)00096-4)

**72. A Simple, Positive Semi-Definite, Heteroskedasticity and Autocorrelation Consistent Covariance Matrix**
Whitney K. Newey, Kenneth D. West · 1987 · 作者／机构论文页摘要或研究说明  
论文给出同时适应异方差和自相关、且构造上半正定的协方差估计，并在给定条件下证明一致性。  
**项目应用**　若估计同日净收益差的标准误，可以用预先指定滞后期的 HAC 作为区块自助结果的交叉检查。 [原始资料](https://doi.org/10.2307/1913610)

**73. Volatility‐Managed Portfolios**
Alan Moreira, Tyler Muir · 2017 · 出版方向 Crossref 登记的作者摘要  
作者发现，在多种股票因子及货币套息组合上，高波动期降低风险会改变风险调整后表现。结果依赖波动与预期收益的关系。  
**项目应用**　对动态仓位另设同风险的固定或波动缩放对照，区分普遍少持仓与真正选对额外仓位的时间。 [原始资料](https://doi.org/10.1111/jofi.12513)

**74. The Statistics of Sharpe Ratios**
Andrew W. Lo · 2002 · 原论文／工作论文开头的作者摘要或方法说明  
Sharpe 比率本身有抽样误差。存在时间相关性时，简单用时间平方根年化可能高估表现，还可能改变策略排名。  
**项目应用**　先报告每个完整交易日的净美元损益分布；若补充年化 Sharpe，应披露自相关处理和零仓位日。 [原始资料](https://doi.org/10.2469/faj.v58.n4.2453)

**75. Does Academic Research Destroy Stock Return Predictability?**
R. David McLean, Jeffrey Pontiff · 2016 · 出版方向 Crossref 登记的作者摘要  
对 97 个已发表的横截面预测量，作者观察到样本外及发表后收益下降；代表性赢家的历史表现不能等同于后续表现。  
**项目应用**　冻结候选后逐日保存可执行信号，并把真正新增行情单列。论文的横截面衰减幅度不能外推为本系统的预期缩水比例。 [原始资料](https://doi.org/10.1111/jofi.12365)

## 报价、交易机制与公司原始披露

[本组逐条核验记录](source_receipts/market_data_execution.json)

**76. Real-time Stock Data**
Alpaca · 原页未标年份 · 发布方原页的相关正文或规则条款  
分钟柱生成后，迟到的成交可能产生更新柱；成交更正另有消息。  
**项目应用**　事后下载的五分钟柱可能已被修订。观察器应保存首次决策时的数据版本。 [原始资料](https://docs.alpaca.markets/us/docs/real-time-stock-pricing-data)

**77. Margin and Short Selling**
Alpaca · 原页未标年份 · 发布方原页的相关正文或规则条款  
资产是否可做空与易借、难借状态有关，难借可能另需券源；购买力还受账户和证券条件影响。  
**项目应用**　历史模型产生做空信号时另记券源缺口，不能从K线证明能借到股票。 [原始资料](https://docs.alpaca.markets/us/docs/margin-and-short-selling)

**78. Auctions**
NYSE · 原页未标年份 · 发布方原页的相关正文或规则条款  
NYSE 的指定做市商可在09:30后才为个股开盘，各市场的撮合时间及不平衡信息发布有区别。  
**项目应用**　首15分钟的异常量含开盘机制影响，用同股票、同钟窗作参照更可解释。 [原始资料](https://www.nyse.com/trade/auctions)

**79. Opening and Closing Crosses**
Nasdaq · 原页未标年份 · 发布方原页的相关正文或规则条款  
纳斯达克公开开收盘撮合安排，开盘前和临收盘发布订单不平衡信息，专用订单有资格限制。  
**项目应用**　开盘集合成交与之后连续交易分开，普通成交量不能充当当时的订单不平衡信号。 [原始资料](https://www.nasdaqtrader.com/Trader.aspx?id=OpenClose)

**80. Limit Up Limit Down Plan**
LULD Plan Participants · 原页未标年份 · 发布方原页的相关正文或规则条款  
个股价格带以此前五分钟的参考价格为基础；处于极限状态后可能触发交易暂停。  
**项目应用**　止损和做空策略在急跌时特别需要核验停牌与报价，普通OHLC柱不足以重建成交队列。 [原始资料](https://www.luldplan.com/)

**81. Market-Wide Circuit Breakers FAQ**
NYSE · 原页未标年份 · 发布方原页的相关正文或规则条款  
全市场熔断参考标普500相对前收的7%、13%、20%三个跌幅，较低两档触发还取决于时段。  
**项目应用**　整市中断和个股独自走弱是两类现象，对照基准本身交易是否连续也要检查。 [原始资料](https://www.nyse.com/publicdocs/nyse/NYSE_MWCB_FAQ.pdf)

**82. Understanding the Market for U.S. Equity Market Data**
NYSE · 原页未标年份 · 发布方原页的相关正文或规则条款  
交易所说明合并行情与专有产品互补，前者给全市场基础报价成交，专有产品可提供更深的单所信息。  
**项目应用**　仅有合并五分钟柱时报告量价条件；挂单深度、排队和撤单另需数据。 [原始资料](https://www.nyse.com/article/understanding-the-market-for-us-equity-market-data)

**83. Daily TAQ**
NYSE · 原页未标年份 · 发布方原页的相关正文或规则条款  
逐日历史数据含全市场成交、报价、NBBO 及管理消息。  
**项目应用**　未来有权限时可直接比较决策时点买卖报价与下一成交，本轮五分钟回放不能恢复这一差额。 [原始资料](https://www.nyse.com/data-products/catalog/daily-taq)

**84. How to Read an 8-K**
U.S. SEC Investor.gov · 原页未标年份 · 发布方原页的相关正文或规则条款  
多数重大事项通常在四个工作日内申报，业绩新闻稿可以早于对应8-K；条目2.02涉及经营结果。  
**项目应用**　区分事件发生、新闻首次披露、申报被接受和系统收到四个时刻。 [原始资料](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins/how-read-8)

**85. SEC Adopts Amendments to Enhance Disclosure of Order Execution Information**
U.S. SEC · 2024 · 发布方原页的相关正文或规则条款  
规则修订按订单大小及类型细分执行，增加有效价差相对报价价差、执行时间等衡量。  
**项目应用**　固定5个基点便于横比；真实集中仓位应另按单量和方向核对执行质量。 [原始资料](https://www.sec.gov/newsroom/press-releases/2024-32)

**86. Responses to Frequently Asked Questions Concerning Rule 201 of Regulation SHO**
U.S. SEC · 原页未标年份 · 发布方原页的相关正文或规则条款  
相对前一常规交易日收盘下跌至少10%可能触发卖空价格测试，通常延续到下一交易日并有例外。  
**项目应用**　把下跌时的模拟空单记录为待验证成交；需当时标记及全国最佳买价才可判断单笔可执行性。 [原始资料](https://www.sec.gov/rules-regulations/staff-guidance/trading-markets-frequently-asked-questions-7)

**87. Short Interest – What It Is, What It Is Not**
FINRA · 原页未标年份 · 发布方原页的相关正文或规则条款  
空头余额为定期未平仓快照，日度卖空成交量反映成交，无法直接推出净空头仓位。  
**项目应用**　金融情绪逻辑不能把高卖空成交量直接读成投资者净看空。 [原始资料](https://www.finra.org/investors/insights/short-interest)

**88. 2265. Extended Hours Trading Risk Disclosure**
FINRA · 原页未标年份 · 发布方原页的相关正文或规则条款  
规则列示延长交易时段可能出现较低流动性、更宽价差、资讯影响放大等情况。  
**项目应用**　盘前披露可以是背景，但不能以常规时段成本假设回填盘前买卖。 [原始资料](https://www.finra.org/rules-guidance/rulebooks/finra-rules/2265)

**89. 5310. Best Execution and Interpositioning**
FINRA · 原页未标年份 · 发布方原页的相关正文或规则条款  
执行质量衡量须考虑当时市场性质、交易大小、类型和可接入的报价。  
**项目应用**　对大额集中单的容量应以报价与成交规模另行验证，回放的收益排名不足以说明实际执行质量。 [原始资料](https://www.finra.org/rules-guidance/rulebooks/finra-rules/5310)

**90. Stop Orders: Factors to Consider During Volatile Markets**
FINRA · 原页未标年份 · 发布方原页的相关正文或规则条款  
触发后转成市价单时，执行价在剧烈波动中可能明显偏离设定价格。  
**项目应用**　将减仓意图和真实或者模拟成交分栏，避免把触发金额误报成最大可亏损额。 [原始资料](https://www.finra.org/investors/insights/stop-orders-factors-consider-during-volatile-markets)

**91. Sandisk Celebrates Nasdaq Listing After Completing Separation from Western Digital**
Sandisk · 2025 · 发布方原页的相关正文或规则条款  
公司宣布完成分拆，并于2025年2月24日以 SNDK 代码作为独立上市公司开始交易。  
**项目应用**　计算14个交易日的相对活动基准前核实证券身份与历史覆盖；不拼接旧主体。 [原始资料](https://investor.sandisk.com/news-releases/news-release-details/sandisk-celebrates-nasdaq-listing-after-completing-separation)

**92. Sandisk Reports Fiscal Fourth Quarter 2025 Financial Results**
Sandisk · 2025 · 发布方原页的相关正文或规则条款  
公告把已实现季度业绩与下一财季展望分列，并同时列出不同会计口径。  
**项目应用**　610 应保存期间、指标和会计口径；没有当时期望值时，乐观展望不足以判定超预期。 [原始资料](https://investor.sandisk.com/news-releases/news-release-details/sandisk-reports-fiscal-fourth-quarter-2025-financial-results)

**93. NVIDIA Announces Financial Results for First Quarter Fiscal 2025**
NVIDIA · 2024 · 发布方原页的相关正文或规则条款  
同一公告包含当季营收、下一季展望及十拆一的股份调整公告。  
**项目应用**　提取多个事件类型，避免把拆股后机械的价格变化用于训练利空标签。 [原始资料](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2025)

**94. Tesla Fourth Quarter 2024 Production, Deliveries & Deployments**
Tesla · 2025 · 发布方原页的相关正文或规则条款  
公司先公布交付及储能部署，明确这些只是两项规模指标，净收入与现金流随后公布。  
**项目应用**　交付披露可标记公司事件，不能把交付量直接当作已经公布的盈利惊喜。 [原始资料](https://ir.tesla.com/press-release/tesla-fourth-quarter-2024-production-deliveries-and-deployments)

**95. Liquidity Measurement Problems in Fast, Competitive Markets: Expensive and Cheap Solutions**
Craig W. Holden, Stacey Jacobsen · 2014 · 作者摘要  
与日度逐笔库比较，按秒时间戳、漏记撤回报价等使月度库估计的价差和价格冲击失真。  
**项目应用**　从五分钟柱得出的成交额可以衡量活动，无法直接估计有效买卖价差。 [原始资料](https://onlinelibrary.wiley.com/doi/10.1111/jofi.12127)

**96. Inferring Trade Direction from Intraday Data**
Charles M. C. Lee, Mark J. Ready · 1991 · 作者摘要  
使用逐笔报价判交易方向时，报价可能比触发它的成交更早入库，价差内部的成交也难分类。  
**项目应用**　当前项目把成交额当参与度；该指标本身不能判断主动买入或主动卖出。 [原始资料](https://doi.org/10.1111/j.1540-6261.1991.tb02683.x)

**97. Closing Auction Order Impact: Size Opportunities Late in the Day**
NYSE · 2024 · 发布方研究正文或规则问答相关章节  
对临近收盘的不平衡消息研究显示，许多大额竞价单被吸收，影响与是否为指数调仓日有关。  
**项目应用**　尾盘流动性比较应标注竞价和调仓时段，不能把竞价样本外推至连续交易。 [原始资料](https://www.nyse.com/data-insights/closing-auction-order-impact-size-opportunities-late-in-the-day)

**98. Closing Auction: Immediate market impact, price drift and transaction cost of trading**
NYSE · 2023 · 发布方研究正文或规则问答相关章节  
用竞价订单不平衡变化相对股票平均收盘竞价量分组，衡量接下来多次更新的参考价变化；冲击随订单规模变化。  
**项目应用**　额外仓位带来的成交成本需相对同期可用流动性衡量；本项目中位成交额只是代理。 [原始资料](https://www.nyse.com/data-insights/closing-auction-immediate-market-impact-price-drift-and-transaction-cost-of-trading)

**99. Selective Disclosure and Insider Trading**
U.S. SEC · 2000 · 发布方研究正文或规则问答相关章节  
Regulation FD 对适用的故意选择性披露要求同时公开；非故意披露则要求及时公开，二者时点不同。  
**项目应用**　事件发生、公众可知、新闻商推送和策略收讫分别建时钟。 [原始资料](https://www.sec.gov/rules-regulations/2000/08/selective-disclosure-insider-trading)

**100. Non-GAAP Financial Measures: Compliance and Disclosure Interpretations**
U.S. SEC · 原页未标年份 · 发布方研究正文或规则问答相关章节  
SEC 工作人员指出跨期不一致的调整可能误导，解释了与 GAAP 不一致的个别调整的风险。  
**项目应用**　业绩惊喜比较须先对齐公司、期间、GAAP口径和预期来源；只凭标题方向不足。 [原始资料](https://www.sec.gov/rules-regulations/staff-guidance/corporation-finance-interpretations/non-gaap-financial-measures)
