"""持久化应用设置；UI 与识别引擎共享这一层，而不彼此耦合。"""

from __future__ import annotations

import json
import math
import re
import sys
from dataclasses import asdict, dataclass, fields, replace
from pathlib import Path

from .constants import GITHUB_REPOSITORY


APP_DIR = (
    Path(sys.executable).resolve().parent
    if getattr(sys, "frozen", False)
    else Path(__file__).resolve().parent.parent
)
CONFIG_PATH = APP_DIR / "fishing_config.json"
DEBUG_IMAGE_PATH = APP_DIR / "fishing_roi_debug.png"

_BASE_RESOLUTION = (1920, 1080)
_BASE_ROI_SIZE = (160, 180)
_COMMON_RESOLUTIONS = ((1920, 1080), (2560, 1440), (3840, 2160))
_COMMON_SCALES = (1.0, 4 / 3, 2.0)
_RESOLUTION_PATTERN = re.compile(r"(\d{3,5})\s*[×xX*]\s*(\d{3,5})")

# F7/F8/F9 保留给校准、启停、诊断；不提供游戏常用字母键，避免内部送键误触。
STOP_HOTKEY_LABELS = {
    "none": "不启用", "esc": "Esc", "pause": "Pause",
    **{f"f{number}": f"F{number}" for number in (1, 2, 3, 4, 5, 6, 10, 11, 12)},
}
RUNTIME_ERROR_RETRY_MIN = 0
RUNTIME_ERROR_RETRY_MAX = 9999
RECOVERY_ATTEMPT_LIMIT_MIN = 1
RECOVERY_ATTEMPT_LIMIT_MAX = 9999


def normalize_stop_hotkey(value: object) -> str:
    key = value.strip().lower() if isinstance(value, str) else "esc"
    return key if key in STOP_HOTKEY_LABELS else "esc"


def stop_shortcuts_label(value: object) -> str:
    """当前可用的停止键；关闭额外停止键时仍保留 F8。"""
    key = normalize_stop_hotkey(value)
    return "F8" if key == "none" else f"F8 / {STOP_HOTKEY_LABELS[key]}"


def normalize_runtime_error_retry_count(value: object) -> int:
    """将临时错误重试次数规范到合法范围；非法值回退默认值 5。"""
    if isinstance(value, bool):
        return 5
    try:
        numeric = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 5
    return max(RUNTIME_ERROR_RETRY_MIN, min(RUNTIME_ERROR_RETRY_MAX, numeric))


def normalize_recovery_attempt_limit(value: object) -> int:
    """将移动恢复失败上限规范到合法范围；非法值回退默认值 5。"""
    if isinstance(value, bool):
        return 5
    try:
        numeric = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError, OverflowError):
        return 5
    return max(RECOVERY_ATTEMPT_LIMIT_MIN, min(RECOVERY_ATTEMPT_LIMIT_MAX, numeric))


def parse_resolution(value: str) -> tuple[int, int] | None:
    """从 UI 显示文本中提取宽高；兼容乘号和普通 x。"""
    match = _RESOLUTION_PATTERN.search(value)
    if match is None:
        return None
    width, height = int(match.group(1)), int(match.group(2))
    if width <= 0 or height <= 0:
        return None
    return width, height


def resolution_label_for_size(width: int, height: int) -> str:
    """将带边框差值的窗口尺寸归到常见 1080p/2K/4K 档位。"""
    width, height = max(1, int(width)), max(1, int(height))
    for common_width, common_height in _COMMON_RESOLUTIONS:
        relative_error = max(
            abs(width - common_width) / common_width,
            abs(height - common_height) / common_height,
        )
        if relative_error <= 0.06:
            return f"{common_width} × {common_height}"
    return f"{width} × {height}"


def scaled_roi_size(width: int, height: int) -> tuple[int, int]:
    """按画面短边比例缩放 ROI，并吸附常见分辨率以容忍窗口边框。"""
    width, height = max(1, int(width)), max(1, int(height))
    scale = min(width / _BASE_RESOLUTION[0], height / _BASE_RESOLUTION[1])
    for common_scale in _COMMON_SCALES:
        if abs(scale - common_scale) <= 0.07:
            scale = common_scale
            break

    def even_size(base: int, minimum: int, maximum: int) -> int:
        value = int(round((base * scale) / 2) * 2)
        return max(minimum, min(maximum, value))

    return even_size(_BASE_ROI_SIZE[0], 100, 640), even_size(
        _BASE_ROI_SIZE[1], 100, 720
    )


@dataclass(slots=True)
class AppConfig:
    """以后新增选项时，在此处加入字段即可自动兼容旧配置文件。"""

    schema_version: int = 22
    button_center: tuple[int, int] | None = None
    monitor_index: int = 1
    display_mode: str = "borderless"
    selected_resolution: str = "1920 × 1080"
    ui_theme: str = "night"
    # 额外的全局停止键；none 关闭，旧配置继续使用 Esc。F8 启停固定保留。
    stop_hotkey: str = "esc"
    roi_width: int = 160
    roi_height: int = 180
    # 默认按实际游戏窗口/所选分辨率缩放；关闭后直接使用上面两个手动值。
    auto_scale_roi: bool = True
    poll_interval_ms: int = 75
    # 临时截图、窗口或识别循环错误最多自动重试次数（0–9999）；0 表示立即暂停。
    runtime_error_retry_count: int = 5
    # ok：OK FeatureSet 图片特征识别（默认）；pixel：旧版颜色/像素兼容识别。
    # 两种模式由用户明确选择，OK 模式不会自动回退到像素规则。
    recognition_backend: str = "ok"
    # 三张参考图的圆形区域中：失效指针约 365、抛竿约 766、上钩鱼体约 1985。
    fish_red_pixel_threshold: int = 1200
    idle_red_pixel_min: int = 180
    idle_red_pixel_max: int = 620
    trigger_consecutive_frames: int = 2
    clear_consecutive_frames: int = 3
    press_cooldown_ms: int = 800
    auto_resume_fishing: bool = True
    auto_recover_idle: bool = True
    recovery_consecutive_frames: int = 3
    recovery_key_hold_ms: int = 180
    recovery_pause_ms: int = 120
    recovery_cooldown_ms: int = 4500
    # ws：W/S 往返恢复；w_only：仅按 W 向前恢复。
    recovery_movement_mode: str = "ws"
    # 连续移动恢复后仍未进入等待上钩状态时停止（1–9999），避免角色不断移动离开钓鱼区。
    recovery_attempt_limit: int = 5
    # 每累计指定次数的 W/S 恢复后，额外短按 W 进行向前补偿；周期为 0 时关闭。
    recovery_forward_compensation_interval: int = 2
    recovery_forward_compensation_taps: int = 1
    # 仅 W 模式：每轮连续按键次数，以及每次按住秒数。
    recovery_w_only_count: int = 1
    recovery_w_only_hold_seconds: float = 0.5
    # stamina_bounce：体力槽中点灰→绿时收鱼；fixed_delay：按自定义秒数收鱼；instant：上钩即收。
    catch_strategy: str = "stamina_bounce"
    fallback_collect_delay_seconds: float = 5.3
    # 模式二的安全上限；普通鱼约 11 秒消失，默认提前 0.5 秒收杆。
    fixed_delay_latest_collect_seconds: float = 10.5
    stamina_scan_interval_ms: int = 60
    stamina_zoom_in_steps: int = 5
    # 模式一检测到跑鱼提示后记录本次上钩持续时间，供下一次计时兜底。
    learned_escape_seconds: float = 0.0
    # window：推荐的指定窗口后台模式；screen：需要游戏保持前台的屏幕坐标模式。
    capture_mode: str = "window"
    # ok：OK 框架的 WGC 截图 + PostMessage；printwindow：旧版兼容实现。
    window_backend: str = "ok"
    target_window_handle: int = 0
    target_window_title: str = ""
    target_button_offset: tuple[int, int] | None = None
    # 指定窗口后台模式下，主界面最小化时显示始终置顶的运行状态栏。
    floating_status_enabled: bool = True
    # 仅调整悬浮栏底色；文字始终保持完全不透明。
    floating_status_opacity: int = 92
    # 背包满时自动进入整理流程；默认关闭，只使用关闭“大胆整理”后的四类简单整理。
    inventory_auto_cleanup_enabled: bool = False
    # 加工次数表示添加到队列的次数，与每次产出的件数无关。
    crafting_recipe: str = "wood"
    crafting_mode: str = "count"
    crafting_count: int = 4
    crafting_queue_capacity: int = 0  # 自动识别可见队列；非 0 时额外核对用户填写的容量。
    # 语音目录按 voice/人物名/事件名N.wav 组织；编号文件为同事件随机音色。
    voice_alerts_enabled: bool = True
    voice_character: str = "新海天"
    # 更新源固定为项目仓库；是否在启动时自动检查由用户设置决定。
    github_repository: str = GITHUB_REPOSITORY
    github_auto_check: bool = True
    # 检测 v2 影子模式：并行运行新识别链并记录对照，不参与决策。
    v2_shadow_enabled: bool = False
    # 检测 v2 决策路径：签名层先判（~0.2ms），unknown 帧降级模板仲裁；
    # 读条定位走降采样粗扫+干净锚点模板。关闭即完全回到旧识别路径。
    v2_vision_enabled: bool = True

    def copy(self, **changes: object) -> "AppConfig":
        return replace(self, **changes)


def effective_roi_size(
    config: AppConfig, source_resolution: tuple[int, int] | None = None
) -> tuple[int, int]:
    """返回引擎实际使用的 ROI；手动模式不改写用户配置值。"""
    if not config.auto_scale_roi:
        return max(1, int(config.roi_width)), max(1, int(config.roi_height))
    resolution = source_resolution or parse_resolution(config.selected_resolution)
    if resolution is None:
        resolution = _BASE_RESOLUTION
    return scaled_roi_size(*resolution)


def default_config() -> AppConfig:
    return AppConfig()


def _coerce_point(value: object) -> tuple[int, int] | None:
    """坐标字段只接受两个数字组成的序列；其余结构一律视为未校准。"""
    if (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(
            isinstance(item, (int, float)) and math.isfinite(item)
            for item in value
        )
    ):
        return int(value[0]), int(value[1])
    return None


def load_config() -> AppConfig:
    if not CONFIG_PATH.exists():
        return default_config()
    try:
        raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default_config()
    if not isinstance(raw, dict):
        return default_config()
    try:
        return _config_from_raw(raw)
    except (AttributeError, KeyError, OverflowError, TypeError, ValueError):
        # 语法正确但结构损坏的配置不应让应用无法启动。
        # OverflowError：json 会把 1e309 解析成 infinity，int(inf) 会抛它。
        return default_config()


def _config_from_raw(raw: dict) -> AppConfig:
    # v2 的 90 px 单阈值会把新版的抛竿图标误判成鱼，升级时弃用它。
    if int(raw.get("schema_version", 0)) < 3:
        raw.pop("red_pixel_threshold", None)
        raw["schema_version"] = 3
    if int(raw.get("schema_version", 0)) < 4:
        raw["schema_version"] = 4
    if int(raw.get("schema_version", 0)) < 5:
        raw["schema_version"] = 5
    if int(raw.get("schema_version", 0)) < 6:
        raw["schema_version"] = 6
    if int(raw.get("schema_version", 0)) < 7:
        raw["schema_version"] = 7
    if int(raw.get("schema_version", 0)) < 8:
        raw["schema_version"] = 8
    if int(raw.get("schema_version", 0)) < 9:
        raw["schema_version"] = 9
    if int(raw.get("schema_version", 0)) < 10:
        raw["learned_escape_seconds"] = 0.0
        raw["schema_version"] = 10
    if int(raw.get("schema_version", 0)) < 11:
        # 升级后明确使用新的默认方案；不把旧像素规则偷偷混入 OK 模式。
        raw["recognition_backend"] = "ok"
        raw["schema_version"] = 11
    if int(raw.get("schema_version", 0)) < 12:
        raw["runtime_error_retry_count"] = 5
        raw["schema_version"] = 12
    if int(raw.get("schema_version", 0)) < 13:
        raw["auto_scale_roi"] = True
        raw["schema_version"] = 13
    if int(raw.get("schema_version", 0)) < 14:
        try:
            raw["fallback_collect_delay_seconds"] = float(
                raw.get("fallback_collect_delay_seconds", 5.3)
            )
        except (TypeError, ValueError):
            raw["fallback_collect_delay_seconds"] = 5.3
        raw["schema_version"] = 14
    if int(raw.get("schema_version", 0)) < 15:
        raw["fixed_delay_latest_collect_seconds"] = 10.5
        raw["schema_version"] = 15
    if int(raw.get("schema_version", 0)) < 16:
        raw["recovery_attempt_limit"] = 5
        raw["schema_version"] = 16
    if int(raw.get("schema_version", 0)) < 17:
        raw["recovery_forward_compensation_interval"] = 2
        raw["recovery_forward_compensation_taps"] = 1
        raw["schema_version"] = 17
    if int(raw.get("schema_version", 0)) < 18:
        raw["recovery_movement_mode"] = "ws"
        raw["recovery_w_only_count"] = 1
        raw["recovery_w_only_hold_seconds"] = 0.5
        raw["schema_version"] = 18
    if int(raw.get("schema_version", 0)) < 19:
        raw["floating_status_enabled"] = True
        raw["schema_version"] = 19
    if int(raw.get("schema_version", 0)) < 20:
        raw["floating_status_opacity"] = 92
        raw["schema_version"] = 20
    if int(raw.get("schema_version", 0)) < 21:
        raw["inventory_auto_cleanup_enabled"] = False
        raw["schema_version"] = 21
    if int(raw.get("schema_version", 0)) < 22:
        raw["voice_alerts_enabled"] = True
        raw["voice_character"] = "新海天"
        raw["schema_version"] = 22
    try:
        raw["fallback_collect_delay_seconds"] = float(
            raw.get("fallback_collect_delay_seconds", 5.3)
        )
    except (TypeError, ValueError):
        raw["fallback_collect_delay_seconds"] = 5.3
    try:
        latest_collect = float(
            raw.get("fixed_delay_latest_collect_seconds", 10.5)
        )
        raw["fixed_delay_latest_collect_seconds"] = (
            latest_collect
            if math.isfinite(latest_collect) and 0.1 <= latest_collect <= 60.0
            else 10.5
        )
    except (TypeError, ValueError):
        raw["fixed_delay_latest_collect_seconds"] = 10.5
    raw["runtime_error_retry_count"] = normalize_runtime_error_retry_count(
        raw.get("runtime_error_retry_count", 5)
    )
    raw["recovery_attempt_limit"] = normalize_recovery_attempt_limit(
        raw.get("recovery_attempt_limit", 5)
    )
    try:
        raw["recovery_forward_compensation_interval"] = max(
            0,
            min(
                20,
                int(raw.get("recovery_forward_compensation_interval", 2)),
            ),
        )
    except (TypeError, ValueError, OverflowError):
        raw["recovery_forward_compensation_interval"] = 2
    try:
        raw["recovery_forward_compensation_taps"] = max(
            1,
            min(10, int(raw.get("recovery_forward_compensation_taps", 1))),
        )
    except (TypeError, ValueError, OverflowError):
        raw["recovery_forward_compensation_taps"] = 1
    if raw.get("recovery_movement_mode") not in {"ws", "w_only"}:
        raw["recovery_movement_mode"] = "ws"
    try:
        raw["recovery_w_only_count"] = max(
            1, min(20, int(raw.get("recovery_w_only_count", 1)))
        )
    except (TypeError, ValueError, OverflowError):
        raw["recovery_w_only_count"] = 1
    try:
        w_only_hold_seconds = float(raw.get("recovery_w_only_hold_seconds", 0.5))
        raw["recovery_w_only_hold_seconds"] = (
            w_only_hold_seconds
            if math.isfinite(w_only_hold_seconds)
            and 0.1 <= w_only_hold_seconds <= 5.0
            else 0.5
        )
    except (TypeError, ValueError, OverflowError):
        raw["recovery_w_only_hold_seconds"] = 0.5
    if raw.get("recognition_backend") not in {"ok", "pixel"}:
        raw["recognition_backend"] = "ok"
    raw["floating_status_enabled"] = bool(
        raw.get("floating_status_enabled", True)
    )
    raw["inventory_auto_cleanup_enabled"] = bool(
        raw.get("inventory_auto_cleanup_enabled", False)
    )
    raw["voice_alerts_enabled"] = bool(
        raw.get("voice_alerts_enabled", True)
    )
    voice_character = raw.get("voice_character", "新海天")
    raw["voice_character"] = (
        voice_character.strip()
        if isinstance(voice_character, str) and voice_character.strip()
        else "新海天"
    )
    try:
        raw["floating_status_opacity"] = max(
            35,
            min(100, int(raw.get("floating_status_opacity", 92))),
        )
    except (TypeError, ValueError, OverflowError):
        raw["floating_status_opacity"] = 92
    # 更新源始终固定在项目自身仓库；是否启动时检查由用户设置决定。
    raw["github_repository"] = GITHUB_REPOSITORY
    raw["github_auto_check"] = bool(raw.get("github_auto_check", True))
    raw["stop_hotkey"] = normalize_stop_hotkey(raw.get("stop_hotkey", "esc"))

    valid_names = {field.name for field in fields(AppConfig)}
    from .crafting import RECIPE_BY_KEY
    if raw.get("crafting_recipe") not in RECIPE_BY_KEY:
        raw["crafting_recipe"] = "wood"
    if raw.get("crafting_mode") not in {"count", "exhaust"}:
        raw["crafting_mode"] = "count"
    try:
        raw["crafting_count"] = max(1, min(10000, int(raw.get("crafting_count", 4))))
    except (TypeError, ValueError, OverflowError):
        raw["crafting_count"] = 4
    from .features.crafting.model import MAX_QUEUE_CAPACITY
    try:
        capacity = int(raw.get("crafting_queue_capacity", 0))
        raw["crafting_queue_capacity"] = capacity if 0 <= capacity <= MAX_QUEUE_CAPACITY else 0
    except (TypeError, ValueError, OverflowError):
        raw["crafting_queue_capacity"] = 0
    values = {name: value for name, value in raw.items() if name in valid_names}
    values["button_center"] = _coerce_point(values.get("button_center"))
    values["target_button_offset"] = _coerce_point(
        values.get("target_button_offset")
    )
    return AppConfig(**values)


def save_config(config: AppConfig) -> None:
    data = asdict(config)
    if config.button_center is not None:
        data["button_center"] = list(config.button_center)
    if config.target_button_offset is not None:
        data["target_button_offset"] = list(config.target_button_offset)
    temporary_path = CONFIG_PATH.with_suffix(".tmp")
    temporary_path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    temporary_path.replace(CONFIG_PATH)
