#!/usr/bin/env python3
"""Launch the cross-platform PyQt6 Signals controller from any directory."""
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'desktop'))
try:
    from signals_app.app import main
except (ImportError,ValueError) as error:
    raise SystemExit('无法启动 PyQt6 上位机：'+str(error)+'\n请参阅 docs/gui.md 安装 PyQt6、pyserial 和 cbor2。')
if __name__=='__main__':
    raise SystemExit(main())
