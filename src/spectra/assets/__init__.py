"""同梱の素材（アプリアイコンの SVG・フォント）。"""

# アプリアイコンは大きさ別に 3 つの SVG を持つ（小さく描くと細い格子がつぶれるので、線を減らして太くした版を使う）。
#   icon_small.svg   16〜48 px 用（経線 2 本と環 1 本）
#   icon_medium.svg  64〜511 px 用（格子を間引いて太くした版。Dock は Retina で 256 px の画像を縮めて表示するので、
#                    そこまでは中間版にしないと線が細すぎて Dock に溶ける）
#   icon.svg         512 px 以上（通常版）
ICON_SMALL_MAX = 48  # 48 px は中間版だと格子がつぶれるので、小サイズ版を使う
ICON_MEDIUM_MAX = 511
ICON_NAMES = ("icon.svg", "icon_medium.svg", "icon_small.svg")


def icon_name(pixels: int) -> str:
    """アプリアイコンを pixels（実際に描く物理ピクセル）の大きさで描くときに使う SVG の名前。"""
    if pixels <= ICON_SMALL_MAX:
        return "icon_small.svg"
    if pixels <= ICON_MEDIUM_MAX:
        return "icon_medium.svg"
    return "icon.svg"
