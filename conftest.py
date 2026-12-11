import sys
from pathlib import Path

root = Path(__file__).parent
sys.path.insert(0, str(root))
# 与仓库原有评测布局保持一致：探针位于 bench/ 时可直接 `import probe`。
sys.path.insert(0, str(root / "bench"))
