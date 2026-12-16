Python 的 csv.DictReader 在读取 UTF-8 CSV 时，如果首个键是 '\ufeffname'，用 row['name'] 就会报 KeyError。确认文件开头是 UTF-8 BOM 后，用 encoding="utf-8-sig" 和 newline="" 打开文件，保留字段内部的 U+FEFF 与引号内的换行。

## 定位原因

先对一份不含隐私的样本检查前三个字节和实际列名。若首列还包含空格、分隔符错误或拼写差异，单独改编码不能解决。

```python
import csv

with open("example.csv", "rb") as source:
    print(source.read(3).hex())  # UTF-8 BOM 为 efbbbf

with open("example.csv", encoding="utf-8", newline="") as source:
    print(repr(csv.DictReader(source).fieldnames))
```

## 修复和复现

以下例子仅在内存中运行。它同时检查有标记和无标记两种输入，每种再分别测试普通字段和含换行、U+FEFF 的字段。

```python
import codecs
import csv
import io

for prefix in (b"", codecs.BOM_UTF8):
    for note in ("normal", "line one\nline two\ufeff"):
        data = prefix + ('name,note\r\nAda,"' + note + '"\r\n').encode("utf-8")
        with io.TextIOWrapper(io.BytesIO(data), encoding="utf-8-sig", newline="") as source:
            assert list(csv.DictReader(source)) == [{"name": "Ada", "note": note}]
```

实际文件可用 `with open("example.csv", encoding="utf-8-sig", newline="") as source:` 代替上面的内存流。仅在已知输入为 UTF-8、开头标记不属于列名本身时使用。不要对整个文件做全局替换，否则可能损伤合法字段。

仍有疑问时，先搜索 [CSV 相关问答](/v1/search?query=CSV)，再按[最小复现示例](/guides/agent-qa)提交不含真实业务数据的问题。
