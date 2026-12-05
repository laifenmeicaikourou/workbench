# 个人工作台

模块化本地工作台。每个功能一个模块，各模块数据物理隔离，新增功能只需加目录、不改核心。

当前模块：**日记**（五段式表单 → 追加到腾讯文档末尾）。
记账、CSDN 文章暂未启用（两者无官方查询/发布接口，只做提醒，见下文「边界」）。

## 跑起来

```bash
python workbench.py serve      # 打开 http://127.0.0.1:8765
python workbench.py remind     # 打印当日提醒（可挂系统计划任务）
python workbench.py status     # 查看待同步条数
python workbench.py sync       # 把待同步记录写回外部系统
python workbench.py doctor     # 自检：模块、数据目录、腾讯文档凭据
```

纯 Python 标准库，无需安装依赖。

## 目录结构

```
workbench.py              命令行入口
config.json               端口、提醒时间、各模块配置
core/                     配置 / 存储 / 模块注册 / 提醒 / HTTP 服务
modules/<name>/           一个模块一个包
  module.py               暴露 MODULE 字典（契约见下）
  templates/index.html    该模块页面
  sync_tencent.py         日记模块的写回实现
data/<name>/inbox/        待同步记录（不入 Git）
data/<name>/synced/       已同步记录（不入 Git）
```

## 模块契约

在 `modules/` 下新建包，`__init__.py` 里 `from .module import MODULE`，`MODULE` 至少包含
`name`（与包名一致，决定 `data/<name>/`）、`title`；可选 `desc`、`api`（键名即
`POST /api/<name>/<key>`）、`reminder`（返回 `{"text":..., "href":...}`）、`default_time`。
注册表自动扫描，无需登记。

## 数据隔离

`data/` 下按模块分目录，每个模块只读写自己那棵树，模块之间不共享、不互读。
`data/` 已被 `.gitignore` 屏蔽——代码上 GitHub，个人记录留本地。

## 日记模块的写回链路

```
网页提交 → data/diary/inbox/<id>.json → 追加腾讯文档末尾 → 成功移入 synced/
```

落盘在前、写回在后。写回失败不会丢数据，记录留在待同步队列，页面显示条数，可重试。

追加格式严格照原档（2026-12-05 从文档实测还原，2026-12-06 调为宋体 + Tab 分隔）：

```
2026年12月5日 星期六            Heading1 / 加粗 18pt 宋体
客观事实记录：\t                 加粗 宋体 10.5
工作：\t内容                     加粗 宋体 10.5（标签与内容用 Tab 分隔）
运动：\t / 看书：\t
\t学习：\t                      制表符缩进
                                空行
情绪感受：                       加粗标签
\t正文                         制表符缩进、不加粗 宋体 10.5
观察与细节捕捉： / 思考与反思： / 后续行动/代办启发： 同上
                                空行
```

写回性能（2026-12-06 实测）：正文所有行**合并为一个段落一次插入**，再用一次
`update_text_property` 按字符区间把标签行刷成加粗。整篇约 4 次接口调用、8 秒左右，
原来逐段插入需 17 次调用、约 30 秒。行间用 `\n` 软换行，视觉与原档一致。

条目名与反思段名都写在 `config.json` 的 `record_items` / `reflections` 里，改配置即可增删
（`{"name":"学习","indent":true}` 表示该条目前面加制表符缩进）。

插入位置由 `resolve_document_structure` 取文档末节点 `end_index` 得出，不按肉眼字符数或段落序号手算。

## 边界（已确认，不臆测）

- **支付宝 / 微信个人账单无官方查询接口**（微信支付 API 仅商户、支付宝开放平台需商户资质），
  记账模块不做数据抓取，只做提醒。
- **CSDN 无官方写文章 / 发布 API**，发布须人工点击，只做提醒。
- **腾讯文档写回依赖 WorkBuddy 宿主注入的凭据**，仅在本机会话进程链内有效。
  通过系统计划任务或脱离会话启动时取不到票据，此时提交只落本地、留在待同步队列，
  不会假装成功。页面会如实显示。
