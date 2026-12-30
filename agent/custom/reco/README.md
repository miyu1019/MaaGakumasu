# agent/custom/reco 识别流程图（work.py）

同目录其余识别器见对应 `.py` 实现。

## WorkChooseTimeAuto

根据当前小时与 `kind`（`show` → `WorkChooseShowTime` 迷你演唱会，`live` → `WorkChooseLiveTime` 直播活动）自动选择工作时长：按 `(12, 8)` 顺序选首个满足 `now.hour + hours < 23` 的时长，否则回退 `12` 小时，并通过 `override_pipeline` 覆写目标节点 `expected`。

```mermaid
flowchart LR
    A[解析参数 kind] --> B{是否为 show 或 live}
    B -->|否| X[返回 None]
    B -->|是| C["计算时长（优先 12h，其次 8h，均需在 23 点前结束，否则 12h）"]
    C --> D[override_pipeline 覆写目标节点 expected]
    D --> E{覆写是否成功}
    E -->|否| X
    E -->|是| F["返回占位框 [0, 0, 1, 1]（detail: 小时数与类型）"]
```

## WorkChooseAuto

```mermaid
flowchart LR
    A[选择页面] --> B1{检测第一页是否有笑脸}
    B1 -->|有| C1{第一个笑脸是否已被选中}
    B1 -->|无| D["向左滑翻至第二页 (400,864 -> 100,864)"]
    C1 -->|未选中| E[返回目标坐标]
    C1 -->|已选中| F1{第一页是否有第二个笑脸}
    F1 -->|有| E
    F1 -->|无| D
    D --> H{检测第二页是否有笑脸}
    H -->|有| C2{第一个笑脸是否已被选中}
    H -->|无| I["向右滑返回第一页 (100,864 -> 400,864)"]
    C2 -->|未选中| E
    C2 -->|已选中| F2{第二页是否有第二个笑脸}
    F2 -->|有| E
    F2 -->|无| I
    I --> J{第一页 OCR 识别好感度}
    J -->|失败| N["返回 box=None（detail: OCR识别失败）"]
    J -->|成功| K[按好感度排序取最高与次高]
    K --> L{最高好感是否已被选中}
    L -->|未选中| E
    L -->|已选中| M[选择第二高好感]
    M --> E
```

## WorkChooseIdol

```mermaid
flowchart LR
    A[选择页面] --> B{第一页是否存在指定 Idol}
    B -->|存在| D[返回匹配坐标]
    B -->|不存在| C["向左滑翻至第二页 (400,864 -> 200,864)"]
    C --> E{第二页是否存在指定 Idol}
    E -->|存在| D
    E -->|不存在| F["返回占位框 [0, 0, 1, 1]（detail: 无文字）"]
```
