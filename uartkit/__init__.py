"""UART kit: PC-side tools for the ESP32 UART kit firmware.

- signal:  raw edge captures (from the ESP32, a file, or synthesized)
- decode:  software UART decoder working on edges
- detect:  works out baud rate, polarity and frame format from a capture
- device:  talks to the ESP32 firmware (control mode and bridge mode)
- gui:     desktop app (PySide6 + pyqtgraph)

Run:  python3 -m uartkit --help
"""

__version__ = "2.0"
