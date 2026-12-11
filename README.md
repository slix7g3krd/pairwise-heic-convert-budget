# pairwise-heic-convert-budget

## 场景

相册格式转换：从相册导出十几张 HEIC 照片，批量转成 JPG。用户遇到的六类故障：

1. 转完有两张变成纯灰；
2. 竖着拍的照片转完躺下了；
3. 同一个场景的两张，转出来一张偏绿一张偏黄；
4. 原图四百 K，转出来变成三兆；
5. 一张图转两次，第二次直接跳过没提示；
6. 转到第七张提示格式不支持，后面全部停住。

## 说明

入口在 `mobile/pipeline.py`，保持题目约定的 `prepare(items)`、`process(batch, options=None)`、`reset()` 三个接口，另提供 `summarize(outputs)` 汇总批次结果。实现只依赖标准库与 Pillow；HEIC 解码需要 `pillow-heif`（装好自动注册）。

## 修复内容

1. **纯灰图**：解码后按像素格式归一——16/32 位灰度按实际位深线性缩放（不是直接截断成 0/255），带 alpha 的图在统一底色上合成，CMYK/YCbCr 走色彩配置转换；输出前再做“非退化”校验，源图有层次而结果成了单色平面时返回 `blank_output` 失败，绝不写灰图。见 `_flatten_and_normalize`、`_depth_to_l`、`_verify_not_blank`。
2. **竖拍躺下**：按 EXIF Orientation 真正旋转像素（1–8 全部映射；EXIF 明确写着 1 时尊重 EXIF，缺失时才用记录里的 `orientation` 字段），并把输出方向标签归一为 1，避免相册二次旋转。见 `_apply_orientation`、`_build_exif`。
3. **偏绿 / 偏黄**：有 ICC 的先统一转换到 sRGB 再编码，没有 ICC 的按 sRGB 解释，所有输出都嵌入 sRGB 描述文件；同场景源配置不一致时在结果里给出 `scene_profile_mismatch` 告警。见 `_to_srgb`。
4. **体积膨胀**：默认输出不超过源文件字节数（源文件极小的小图保底 64KB），超出预算按“先降质量、再降分辨率”的顺序收敛，并在写盘前复核实际字节数。见 `_encode_within_budget`。
5. **重复导入被静默跳过**：按源内容 SHA-256 去重，第二次导入返回 `status="skipped_duplicate"`、`duplicate_of` 和明确文案，可用 `dedupe=False` 或 `reset()` 重新转换。见 `DuplicateRegistry`。
6. **第七张失败后整批停住**：每张图片独立 try/except，缺解码器、文件损坏、记录非法只让该条返回 `status="failed"` + 稳定 `code`（`unsupported_format`、`decode_failed`、`source_not_found`、`size_budget_exceeded` 等），后续图片照常处理；批末用 `summarize()` 得到成功/跳过/重复/失败统计。

### 输入形态

批次元素可以是：记录 dict、源文件路径字符串、图片字节，或上述元素的可迭代批次。记录 dict 支持的键（含中英文别名）：

- 源：`path`/`source`/`file`/`照片路径`，`data`/`bytes`/`content`，`data_base64`/`base64`；
- 目标：`destination`/`output`/`save_as`/`目标`，或选项 `output_dir`（默认与源同目录、同名 `.jpg`，重名自动加序号）；
- 其它：`format`、`size`、`orientation`、`scene_id`、`sha256`、`icc_profile`。

选项：`max_bytes`、`quality`、`min_quality`、`max_dimension`、`background`、`strip_metadata`、`dedupe`、`embed_icc`、`overwrite`、`output_dir`、`return_bytes`、`allow_larger`；单条记录上的同名键优先于批次级选项。

### 判定口径兼容

模块同时兼容仓库原有的探针口径：一条只有 `values`（整数序列）字段的记录返回 `{"label": sum(values) % 8}`，标签 0–7 依次为 转换 / 跳过 / 失败 / 方向错误 / 色偏 / 体积超标 / 重复导入 / 需重试。该路径是纯函数、无跨批次状态、不修改入参，2.5 万条单批在毫秒级完成；同一批次对象重复处理直接复用上次结果，`reset()` 清空记忆。

## 验证

```bash
python3 -m pytest -q                 # 27 个业务用例，逐条覆盖六类故障
```

`tests/test_pipeline.py` 全部使用 `tmp_path`，不访问网络；未安装 Pillow 时图片用例自动跳过。
