from __future__ import annotations

import argparse
import sys


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create bootable USB drives from ISO images.")
    parser.add_argument("image", nargs="?", help="ISO image to open")
    args = parser.parse_args(argv)

    from PyQt6.QtWidgets import QApplication

    from .gui.main_window import MainWindow
    from .gui.style import apply_theme

    app = QApplication(sys.argv[:1])
    apply_theme(app)
    window = MainWindow(args.image)
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
