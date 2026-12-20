"""在可用的本地端口运行内部常驻服务：转发到 backend.composition.entry 的可执行入口。"""

from .composition.entry import main

if __name__ == "__main__":
    main()
