"""Action handler for processing AI model outputs."""

import time
from dataclasses import dataclass
from typing import Any, Callable

from phone_agent.adb import (
    back,
    clear_text,
    detect_and_set_adb_keyboard,
    double_tap,
    get_display_insets,
    get_device_resolution,
    home,
    launch_app,
    long_press,
    restore_keyboard,
    swipe,
    tap,
    type_text,
)


@dataclass
class ActionResult:
    """Result of an action execution."""

    success: bool
    should_finish: bool
    message: str | None = None
    requires_confirmation: bool = False


class ActionHandler:
    """
    Handles execution of actions from AI model output.

    Args:
        device_id: Optional ADB device ID for multi-device setups.
        confirmation_callback: Optional callback for sensitive action confirmation.
            Should return True to proceed, False to cancel.
        takeover_callback: Optional callback for takeover requests (login, captcha).
    """

    def __init__(
        self,
        device_id: str | None = None,
        confirmation_callback: Callable[[str], bool] | None = None,
        takeover_callback: Callable[[str], None] | None = None,
    ):
        self.device_id = device_id
        self.confirmation_callback = confirmation_callback or self._default_confirmation
        self.takeover_callback = takeover_callback or self._default_takeover
        self._device_resolution: tuple[int, int] | None = None
        self._display_insets: dict[str, int] | None = None

    def execute(
        self, action: dict[str, Any], screen_width: int, screen_height: int
    ) -> ActionResult:
        """
        Execute an action from the AI model.

        Args:
            action: The action dictionary from the model.
            screen_width: Current screen width in pixels.
            screen_height: Current screen height in pixels.

        Returns:
            ActionResult indicating success and whether to finish.
        """
        action_type = action.get("_metadata")

        if action_type == "finish":
            return ActionResult(
                success=True, should_finish=True, message=action.get("message")
            )

        if action_type != "do":
            return ActionResult(
                success=False,
                should_finish=True,
                message=f"Unknown action type: {action_type}",
            )

        action_name = action.get("action")
        handler_method = self._get_handler(action_name)

        if handler_method is None:
            return ActionResult(
                success=False,
                should_finish=False,
                message=f"Unknown action: {action_name}",
            )

        try:
            return handler_method(action, screen_width, screen_height)
        except Exception as e:
            return ActionResult(
                success=False, should_finish=False, message=f"Action failed: {e}"
            )

    def _get_handler(self, action_name: str) -> Callable | None:
        """Get the handler method for an action."""
        handlers = {
            "Launch": self._handle_launch,
            "Tap": self._handle_tap,
            "Type": self._handle_type,
            "Type_Name": self._handle_type,
            "Swipe": self._handle_swipe,
            "Back": self._handle_back,
            "Home": self._handle_home,
            "Double Tap": self._handle_double_tap,
            "Long Press": self._handle_long_press,
            "Wait": self._handle_wait,
            "Take_over": self._handle_takeover,
            "Note": self._handle_note,
            "Call_API": self._handle_call_api,
            "Interact": self._handle_interact,
        }
        return handlers.get(action_name)

    def _convert_relative_to_absolute(
        self, element: list[int], screen_width: int, screen_height: int
    ) -> tuple[int, int]:
        """Convert relative coordinates (0-1000) to absolute pixels."""
        x = int(element[0] / 1000 * screen_width)
        y = int(element[1] / 1000 * screen_height)
        return self._clamp_to_safe_area(x, y, screen_width, screen_height)

    def _get_device_resolution(self) -> tuple[int, int] | None:
        """Lazily fetch and cache the device resolution."""
        if self._device_resolution is None:
            self._device_resolution = get_device_resolution(self.device_id)
        return self._device_resolution

    def _get_display_insets(self) -> dict[str, int] | None:
        """Lazily fetch and cache system bar insets."""
        if self._display_insets is None:
            self._display_insets = get_display_insets(self.device_id)
        return self._display_insets

    @staticmethod
    def _align_device_resolution(
        device_width: int, device_height: int, screenshot_width: int, screenshot_height: int
    ) -> tuple[int, int]:
        """
        Align device resolution orientation to match the screenshot.

        Some OEMs always report landscape sizes (width > height) via `wm size`
        even when the screenshot is portrait, which leads to shifted taps.
        """
        if screenshot_width <= 0 or screenshot_height <= 0:
            return device_width, device_height

        diff_direct = abs(device_width - screenshot_width) + abs(device_height - screenshot_height)
        diff_swapped = abs(device_width - screenshot_height) + abs(device_height - screenshot_width)

        tolerance = 40  # Allow small offset from status/navigation bars
        if diff_swapped + tolerance < diff_direct:
            return device_height, device_width
        return device_width, device_height

    def _clamp_to_safe_area(
        self, x: int, y: int, screenshot_width: int, screenshot_height: int
    ) -> tuple[int, int]:
        """
        Clamp coordinates to the safe display area (excluding system bars).
        """
        insets = self._get_display_insets()
        device_resolution = self._get_device_resolution()

        if (
            not insets
            or not device_resolution
            or screenshot_width <= 0
            or screenshot_height <= 0
        ):
            return x, y

        device_width, device_height = self._align_device_resolution(
            device_resolution[0], device_resolution[1], screenshot_width, screenshot_height
        )
        if device_width <= 0 or device_height <= 0:
            return x, y

        # Convert insets from device space to screenshot space
        scale_x = screenshot_width / device_width
        scale_y = screenshot_height / device_height

        left = int(insets.get("left", 0) * scale_x)
        right = int(insets.get("right", 0) * scale_x)
        top = int(insets.get("top", 0) * scale_y)
        bottom = int(insets.get("bottom", 0) * scale_y)

        safe_left = max(0, min(screenshot_width - 1, left))
        safe_top = max(0, min(screenshot_height - 1, top))
        safe_right = max(safe_left + 1, screenshot_width - max(0, right))
        safe_bottom = max(safe_top + 1, screenshot_height - max(0, bottom))

        clamped_x = min(max(x, safe_left), safe_right - 1)
        clamped_y = min(max(y, safe_top), safe_bottom - 1)
        return clamped_x, clamped_y

    def _scale_to_device_coordinates(
        self,
        x: int,
        y: int,
        screenshot_width: int,
        screenshot_height: int,
    ) -> tuple[int, int]:
        """
        Scale screenshot coordinates to physical device coordinates.

        This handles devices whose input coordinate space differs from
        the screenshot resolution (e.g., tablets with 2712x1220 screens).
        """
        device_resolution = self._get_device_resolution()
        if (
            not device_resolution
            or screenshot_width <= 0
            or screenshot_height <= 0
        ):
            return x, y

        device_width, device_height = device_resolution
        device_width, device_height = self._align_device_resolution(
            device_width, device_height, screenshot_width, screenshot_height
        )
        if device_width <= 0 or device_height <= 0:
            return x, y

        scale_x = device_width / screenshot_width
        scale_y = device_height / screenshot_height

        scaled_x = int(x * scale_x)
        scaled_y = int(y * scale_y)

        # Clamp to device bounds to avoid out-of-range taps
        scaled_x = max(0, min(device_width - 1, scaled_x))
        scaled_y = max(0, min(device_height - 1, scaled_y))
        return scaled_x, scaled_y

    def _handle_launch(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle app launch action."""
        app_name = action.get("app")
        if not app_name:
            return ActionResult(False, False, "No app name specified")

        success = launch_app(app_name, self.device_id)
        if success:
            return ActionResult(True, False)
        return ActionResult(False, False, f"App not found: {app_name}")

    def _handle_tap(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle tap action."""
        element = action.get("element")
        if not element:
            return ActionResult(False, False, "No element coordinates")

        x, y = self._convert_relative_to_absolute(element, width, height)
        x, y = self._scale_to_device_coordinates(x, y, width, height)

        # Check for sensitive operation
        if "message" in action:
            if not self.confirmation_callback(action["message"]):
                return ActionResult(
                    success=False,
                    should_finish=True,
                    message="User cancelled sensitive operation",
                )

        tap(x, y+100, self.device_id)
        return ActionResult(True, False)

    def _handle_type(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle text input action."""
        text = action.get("text", "")

        # Switch to ADB keyboard
        original_ime = detect_and_set_adb_keyboard(self.device_id)
        time.sleep(1.0)

        # Clear existing text and type new text
        clear_text(self.device_id)
        time.sleep(1.0)

        type_text(text, self.device_id)
        time.sleep(1.0)

        # Restore original keyboard
        restore_keyboard(original_ime, self.device_id)
        time.sleep(1.0)

        return ActionResult(True, False)

    def _handle_swipe(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle swipe action."""
        start = action.get("start")
        end = action.get("end")

        if not start or not end:
            return ActionResult(False, False, "Missing swipe coordinates")

        start_x, start_y = self._convert_relative_to_absolute(start, width, height)
        end_x, end_y = self._convert_relative_to_absolute(end, width, height)
        start_x, start_y = self._scale_to_device_coordinates(start_x, start_y, width, height)
        end_x, end_y = self._scale_to_device_coordinates(end_x, end_y, width, height)

        swipe(start_x, start_y, end_x, end_y, device_id=self.device_id)
        return ActionResult(True, False)

    def _handle_back(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle back button action."""
        back(self.device_id)
        return ActionResult(True, False)

    def _handle_home(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle home button action."""
        home(self.device_id)
        return ActionResult(True, False)

    def _handle_double_tap(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle double tap action."""
        element = action.get("element")
        if not element:
            return ActionResult(False, False, "No element coordinates")

        x, y = self._convert_relative_to_absolute(element, width, height)
        x, y = self._scale_to_device_coordinates(x, y, width, height)
        double_tap(x, y, self.device_id)
        return ActionResult(True, False)

    def _handle_long_press(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle long press action."""
        element = action.get("element")
        if not element:
            return ActionResult(False, False, "No element coordinates")

        x, y = self._convert_relative_to_absolute(element, width, height)
        x, y = self._scale_to_device_coordinates(x, y, width, height)
        long_press(x, y, device_id=self.device_id)
        return ActionResult(True, False)

    def _handle_wait(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle wait action."""
        duration_str = action.get("duration", "1 seconds")
        try:
            duration = float(duration_str.replace("seconds", "").strip())
        except ValueError:
            duration = 1.0

        time.sleep(duration)
        return ActionResult(True, False)

    def _handle_takeover(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle takeover request (login, captcha, etc.)."""
        message = action.get("message", "User intervention required")
        self.takeover_callback(message)
        return ActionResult(True, False)

    def _handle_note(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle note action (placeholder for content recording)."""
        # This action is typically used for recording page content
        # Implementation depends on specific requirements
        return ActionResult(True, False)

    def _handle_call_api(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle API call action (placeholder for summarization)."""
        # This action is typically used for content summarization
        # Implementation depends on specific requirements
        return ActionResult(True, False)

    def _handle_interact(self, action: dict, width: int, height: int) -> ActionResult:
        """Handle interaction request (user choice needed)."""
        # This action signals that user input is needed
        return ActionResult(True, False, message="User interaction required")

    @staticmethod
    def _default_confirmation(message: str) -> bool:
        """Default confirmation callback using console input."""
        response = input(f"Sensitive operation: {message}\nConfirm? (Y/N): ")
        return response.upper() == "Y"

    @staticmethod
    def _default_takeover(message: str) -> None:
        """Default takeover callback using console input."""
        input(f"{message}\nPress Enter after completing manual operation...")


def parse_action(response: str) -> dict[str, Any]:
    """
    Parse action from model response.

    Args:
        response: Raw response string from the model.

    Returns:
        Parsed action dictionary.

    Raises:
        ValueError: If the response cannot be parsed.
    """
    try:
        # Try to evaluate as Python dict/function call
        response = response.strip()
        if response.startswith("do"):
            action = eval(response)
        elif response.startswith("finish"):
            action = {
                "_metadata": "finish",
                "message": response.replace("finish(message=", "")[1:-2],
            }
        else:
            raise ValueError(f"Failed to parse action: {response}")
        return action
    except Exception as e:
        raise ValueError(f"Failed to parse action: {e}")


def do(**kwargs) -> dict[str, Any]:
    """Helper function for creating 'do' actions."""
    kwargs["_metadata"] = "do"
    return kwargs


def finish(**kwargs) -> dict[str, Any]:
    """Helper function for creating 'finish' actions."""
    kwargs["_metadata"] = "finish"
    return kwargs
