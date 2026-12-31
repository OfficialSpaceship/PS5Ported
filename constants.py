APP_NAME = "PS5Ported"
SCREEN_WIDTH = 1920
SCREEN_HEIGHT = 1080
FPS = 60

BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
PS_BLUE = (0, 112, 209)
PS_LIGHT_BLUE = (0, 170, 255)
PS_DARK_BLUE = (0, 40, 95)
DARK_BG = (10, 10, 22)
CARD_BG = (22, 22, 38)
CARD_BG_HOVER = (38, 38, 58)
TEXT_DIM = (180, 180, 195)
TEXT_DIMMER = (110, 110, 130)
OVERLAY_BG = (15, 15, 24, 235)
SETTINGS_BG = (12, 12, 24)
ACCENT_GLOW = (0, 112, 209, 80)
TOGGLE_ON = PS_BLUE
TOGGLE_OFF = (50, 50, 68)

STATUS_BAR_HEIGHT = 54
CARD_WIDTH = 170
CARD_HEIGHT = 220
CARD_GAP = 20
CARD_SELECTED_SCALE = 1.18
NAV_HINTS_HEIGHT = 48

BOOT_DURATION = 4.8

def lerp(a, b, t):
    return a + (b - a) * t

def lerp_color(c1, c2, t):
    return (
        int(lerp(c1[0], c2[0], t)),
        int(lerp(c1[1], c2[1], t)),
        int(lerp(c1[2], c2[2], t)),
    )

def clamp(val, mn, mx):
    return max(mn, min(mx, val))
