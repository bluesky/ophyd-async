from __future__ import annotations

import asyncio
import logging
import sys
import time
import typing
from collections.abc import (
    AsyncGenerator,
    Awaitable,
    Callable,
    Iterable,
    Mapping,
    Sequence,
)
from dataclasses import dataclass
from enum import Enum, EnumMeta, StrEnum
from functools import cached_property, lru_cache
from typing import (
    Any,
    Generic,
    Literal,
    ParamSpec,
    TypeVar,
    get_args,
    get_origin,
    get_type_hints,
)

import numpy as np
from pydantic import BaseModel, ConfigDict

T = TypeVar("T")
T_co = TypeVar("T_co", covariant=True)
V = TypeVar("V")
P = ParamSpec("P")
Callback = Callable[[T], None]
DEFAULT_TIMEOUT = 10.0

logger = logging.getLogger("ophyd_async")


class UppercaseNameEnumMeta(EnumMeta):
    def __new__(cls, *args, **kwargs):
        ret = super().__new__(cls, *args, **kwargs)
        lowercase_names = [x.name for x in ret if not x.name.isupper()]  # type: ignore
        if lowercase_names:
            raise TypeError(f"Names {lowercase_names} should be uppercase")
        return ret


class AnyStringUppercaseNameEnumMeta(UppercaseNameEnumMeta):
    def __call__(cls, value, *args, **kwargs):  # type: ignore
        """Return given value if it is a string and not a member of the enum.

        If the value is not a string or is an enum member, default enum behavior
        is applied. Type checking will complain if provided arbitrary string.

        Returns:
            Union[str, SubsetEnum]: If the value is a string and not a member of the
            enum, the string is returned as is. Otherwise, the corresponding enum
            member is returned.

        Raises:
            ValueError: If the value is not a string and cannot be converted to an enum
            member.

        """
        try:
            return super().__call__(value, *args, **kwargs)
        except ValueError:
            if isinstance(value, str):
                return value
            raise


class StrictEnum(StrEnum, metaclass=UppercaseNameEnumMeta):
    """All members should exist in the Backend, and there will be no extras."""


class SubsetEnum(StrEnum, metaclass=AnyStringUppercaseNameEnumMeta):
    """All members should exist in the Backend, but there may be extras."""


class SupersetEnum(StrEnum, metaclass=UppercaseNameEnumMeta):
    """Some members should exist in the Backend, and there should be no extras."""


EnumTypes = StrictEnum | SubsetEnum | SupersetEnum


CALCULATE_TIMEOUT = "CALCULATE_TIMEOUT"
"""Sentinel used to implement ``myfunc(timeout=CalculateTimeout)``

This signifies that the function should calculate a suitable non-zero
timeout itself
"""


CalculatableTimeout = float | None | Literal["CALCULATE_TIMEOUT"]


class NotConnectedError(Exception):
    """Exception to be raised if a `Device.connect` is cancelled.

    :param errors:
        Mapping of device name to Exception or another NotConnectedError.
        Alternatively a string with the signal error text.
    """

    _indent_width = "    "

    def __init__(self, errors: str | Mapping[str, Exception]):
        self._errors = errors

    @property
    def sub_errors(self) -> Mapping[str, Exception]:
        if isinstance(self._errors, dict):
            return self._errors.copy()
        else:
            return {}

    def _format_sub_errors(self, name: str, error: Exception, indent="") -> str:
        if isinstance(error, NotConnectedError):
            error_txt = ":" + error.format_error_string(indent + self._indent_width)
        elif isinstance(error, Exception):
            error_txt = ": " + err_str + "\n" if (err_str := str(error)) else "\n"
        else:
            raise RuntimeError(
                f"Unexpected type `{type(error)}`, expected an Exception"
            )

        string = f"{indent}{name}: {type(error).__name__}" + error_txt
        return string

    def format_error_string(self, indent="") -> str:
        if not isinstance(self._errors, dict) and not isinstance(self._errors, str):
            raise RuntimeError(
                f"Unexpected type `{type(self._errors)}` expected `str` or `dict`"
            )

        if isinstance(self._errors, str):
            return " " + self._errors + "\n"

        string = "\n"
        for name, error in self._errors.items():
            string += self._format_sub_errors(name, error, indent=indent)
        return string

    def __str__(self) -> str:
        return self.format_error_string(indent="")

    @classmethod
    def with_other_exceptions_logged(
        cls, exceptions: Mapping[str, Exception]
    ) -> NotConnectedError:
        for name, exception in exceptions.items():
            if not isinstance(exception, NotConnectedError):
                logger.exception(
                    f"device `{name}` raised unexpected exception "
                    f"{type(exception).__name__}",
                    exc_info=exception,
                )
        return NotConnectedError(exceptions)


@dataclass(frozen=True)
class WatcherUpdate(Generic[T]):
    """A dataclass such that, when expanded, it provides the kwargs for a watcher."""

    current: T
    """The current value, where it currently is."""

    initial: T
    """The initial value, where it was when it started."""

    target: T
    """The target value, where it will be when it finishes."""

    name: str | None = None
    """An optional name for the device, if available."""

    unit: str | None = None
    """Units of the value, if applicable."""

    precision: float | None = None
    """How many decimal places the value should be displayed to."""

    fraction: float | None = None
    """The fraction of the way between initial and target."""

    time_elapsed: float | None = None
    """The time elapsed since the start of the operation."""

    time_remaining: float | None = None
    """The time remaining until the operation completes."""


async def wait_for_connection(**coros: Awaitable[None]):
    """Call many underlying signals, accumulating exceptions and returning them.

    Expected kwargs should be a mapping of names to coroutine tasks to execute.
    """
    exceptions: dict[str, Exception] = {}
    if len(coros) == 1:
        # Single device optimization
        name, coro = coros.popitem()
        try:
            await coro
        except Exception as exc:
            exceptions[name] = exc
    else:
        # Use gather to connect in parallel
        results = await asyncio.gather(*coros.values(), return_exceptions=True)
        for name, result in zip(coros, results, strict=False):
            if isinstance(result, Exception):
                exceptions[name] = result

    if exceptions:
        raise NotConnectedError.with_other_exceptions_logged(exceptions)


# Cache get_type_hints calls to avoid expensive introspection across the codebase
@lru_cache(maxsize=512)
def cached_get_type_hints(cls: type, include_extras: bool = False) -> dict[str, Any]:
    """Get type hints with caching to avoid expensive introspection."""
    return get_type_hints(cls, include_extras=include_extras)


# Cache get_origin calls to avoid expensive type introspection
@lru_cache(maxsize=512)
def cached_get_origin(tp: Any) -> Any:
    """Get the origin of a type with caching."""
    return get_origin(tp)


def get_unaliased_origin(tp: Any) -> Any:
    """Get the origin of a type, looking through a `type` alias to what it stands for.

    NumPy 2.5 makes `npt.NDArray` a `type` alias, so `NDArray[np.float64]` has the
    alias as its origin rather than `np.ndarray`. Use this instead of
    `cached_get_origin` wherever the annotation might be an array type.
    """
    origin = cached_get_origin(tp)
    if sys.version_info >= (3, 12) and isinstance(origin, typing.TypeAliasType):
        return cached_get_origin(origin.__value__)
    return origin


def get_dtype(datatype: Any) -> np.dtype:
    """Get the runtime dtype from a numpy ndarray type annotation.

    Raises `TypeError` if the element type has no numpy dtype, rather than
    silently returning the object dtype that numpy falls back to.

    ```python
    >>> from ophyd_async.core import Array1D
    >>> import numpy as np
    >>> get_dtype(Array1D[np.int8])
    dtype('int8')

    ```
    """
    if not get_unaliased_origin(datatype) == np.ndarray:
        raise TypeError(f"Expected Array1D[dtype], got {datatype}")
    args = get_args(datatype)
    # datatype = numpy.ndarray[typing.Any, numpy.dtype[numpy.float64]] has args
    # (shape, dtype[float64]); NumPy 2.5's NDArray[numpy.float64] has (float64,)
    scalar = args[0] if len(args) == 1 else get_args(args[1])[0]
    dtype = np.dtype(scalar)
    if dtype == np.object_:
        raise TypeError(f"{scalar} has no numpy dtype")
    return dtype


def get_ndim(datatype: type) -> int | None:
    """Get the number of dimensions from a numpy ndarray type annotation.

    Returns None if the annotation leaves the shape unconstrained, as in
    `np.ndarray[Any, np.dtype[np.int8]]` or `npt.NDArray[np.int8]`.

    ```python
    >>> from ophyd_async.core import Array1D
    >>> import numpy as np
    >>> get_ndim(Array1D[np.int8])
    1

    ```
    """
    if not get_unaliased_origin(datatype) == np.ndarray:
        raise TypeError(f"Expected Array1D[dtype], got {datatype}")
    # datatype = numpy.ndarray[tuple[int], numpy.dtype[numpy.int8]]
    # so the number of shape arguments is the number of dimensions, unless it is
    # variadic (tuple[Any, ...]) or unparametrized (Any)
    shape = get_args(get_args(datatype)[0])
    if not shape or Ellipsis in shape:
        return None
    return len(shape)


def get_enum_cls(datatype: type | None) -> type[EnumTypes] | None:
    """Get the enum class from a datatype.

    :raises TypeError: if type is not a [](#StrictEnum) or [](#SubsetEnum)
    or [](#SupersetEnum) subclass
    ```python
    >>> from ophyd_async.core import StrictEnum
    >>> from collections.abc import Sequence
    >>> class MyEnum(StrictEnum):
    ...     A = "A value"
    >>> get_enum_cls(str)
    >>> get_enum_cls(MyEnum)
    <enum 'MyEnum'>
    >>> get_enum_cls(Sequence[MyEnum])
    <enum 'MyEnum'>

    ```
    """
    if cached_get_origin(datatype) is Sequence:
        datatype = get_args(datatype)[0]
    datatype = get_origin_class(datatype)
    if datatype and issubclass(datatype, Enum):
        if not issubclass(datatype, EnumTypes):
            raise TypeError(
                f"{datatype} should inherit from ophyd_async.core.SubsetEnum "
                "or ophyd_async.core.StrictEnum "
                "or ophyd_async.core.SupersetEnum."
            )
        return datatype
    return None


def get_supported_values(
    source: str,
    datatype: type[T],
    source_choices: Sequence[str],
) -> Mapping[str, T | str]:
    """Map each choice of the source to a member of the enum datatype.

    :param source: the PV or TRL, for the error message
    :param datatype: the enum class, or a sequence of it
    :param source_choices: the choices the control system has
    :raises TypeError: if the enum members do not match the choices
    """
    enum_cls = get_enum_cls(datatype)
    if not enum_cls:
        raise TypeError(f"{datatype} is not an Enum")
    choices = [v.value for v in enum_cls]
    error_msg = (
        f"{source} has choices {source_choices}, but {datatype} requested {choices} "
    )
    if issubclass(enum_cls, StrictEnum):
        if set(choices) != set(source_choices):
            raise TypeError(error_msg + "to be strictly equal to them.")
    elif issubclass(enum_cls, SubsetEnum):
        if not set(choices).issubset(source_choices):
            raise TypeError(error_msg + "to be a subset of them.")
    elif issubclass(enum_cls, SupersetEnum):
        if not set(source_choices).issubset(choices):
            raise TypeError(error_msg + "to be a superset of them.")
    else:
        raise TypeError(f"{datatype} is not a StrictEnum, SubsetEnum, or SupersetEnum")
    # Create a map from the string value to the enum instance
    # For StrictEnum and SupersetEnum, all values here will be enum values
    # For SubsetEnum, only the values in choices will be enum values, the rest will be
    # strings
    supported_values = {x: enum_cls(x) for x in source_choices}
    return supported_values


def get_unique(values: Mapping[str, T], types: str) -> T:
    """If all values are the same, return that value, otherwise raise TypeError.

    :param values: the values by label
    :param types: what the values are, for the error message

    ```python
    >>> get_unique({"a": 1, "b": 1}, "integers")
    1
    >>> get_unique({"a": 1, "b": 2}, "integers")
    Traceback (most recent call last):
     ...
    TypeError: Differing integers: a has 1, b has 2

    ```
    """
    set_values = set(values.values())
    if len(set_values) != 1:
        diffs = ", ".join(f"{k} has {v}" for k, v in values.items())
        raise TypeError(f"Differing {types}: {diffs}")
    return set_values.pop()


async def merge_gathered_dicts(
    coros: Iterable[Awaitable[dict[str, T]]],
) -> dict[str, T]:
    """Merge dictionaries produced by a sequence of coroutines.

    Can be used for merging `read()` or `describe()`.

    :example:
    ```python
    combined_read = await merge_gathered_dicts(s.read() for s in signals)
    ```
    """
    return merge_dicts(await asyncio.gather(*coros))


def merge_dicts(dicts: Iterable[Mapping[str, T]]) -> dict[str, T]:
    """Merge dictionaries, raising if any key appears in more than one.

    :example:
    ```python
    merged = merge_dicts([{"a": 1}, {"b": 2}])
    ```
    """
    ret: dict[str, T] = {}
    duplicates: list[str] = []
    for result in dicts:
        for key in result:
            if key in ret:
                duplicates.append(key)
            else:
                ret[key] = result[key]
    if duplicates:
        duplicate_keys = ", ".join(sorted(set(duplicates)))
        if duplicate_keys:
            msg = f"Duplicate keys found while merging dictionaries: {duplicate_keys}"
        else:
            msg = "Have you remembered to name the Device?"
        raise ValueError(msg)
    return ret


async def gather_dict(coros: Mapping[T, Awaitable[V]]) -> dict[T, V]:
    """Await the values of a dictionary in parallel, keeping the keys."""
    results = await asyncio.gather(*coros.values())
    return dict(zip(coros, results, strict=True))


def in_micros(t: float) -> int:
    """Convert between a seconds and microseconds.

    :param t: A time in seconds
    :return: A time in microseconds, rounded up to the nearest whole microsecond
    :raises ValueError: if t < 0
    """
    if t < 0:
        raise ValueError(f"Expected a positive time in seconds, got {t!r}")
    return int(np.ceil(t * 1e6))


@lru_cache(maxsize=512)
def get_origin_class(annotatation: Any) -> type | None:
    """Get the origin class of a type annotation with caching."""
    origin = get_unaliased_origin(annotatation) or annotatation
    if isinstance(origin, type):
        return origin
    return None


class Reference(Generic[T]):
    """Hide an object behind a reference.

    Used to opt out of the naming/parent-child relationship of `Device`.

    :example:
    ```python
    class DeviceWithRefToSignal(Device):
        def __init__(self, signal: SignalRW[int]):
            self.signal_ref = Reference(signal)
            super().__init__()

        def set(self, value) -> AsyncStatus:
            return self.signal_ref().set(value + 1)
    ```
    """

    def __init__(self, obj: T):
        self._obj = obj

    def __call__(self) -> T:
        return self._obj


class ConfinedModel(BaseModel):
    """A base class confined to explicitly defined fields in the model schema."""

    model_config = ConfigDict(
        extra="forbid",
    )


def error_if_none(value: T | None, msg: str) -> T:
    """Check and return the value if not None.

    :param value: The value to check
    :param msg: The `RuntimeError` message to raise if it is None
    :raises RuntimeError: If the value is None
    :returns: The value if not None

    Used to implement a pattern where a variable is None at init, then
    changed by a method, then used in a later method.
    """
    if value is None:
        raise RuntimeError(msg)
    return value


def non_zero(value):
    """Return True if the value cast to an int is not zero."""
    return int(value) != 0


def abstract_cached_property(func: Callable[[Any], T]) -> cached_property[T]:
    """A `cached_property` that `ABCMeta` treats as abstract.

    Stack it on `@abstractmethod`. pyright reads the `@abstractmethod`, but
    `functools.cached_property` does not forward its `__isabstractmethod__`, so at
    runtime the class would stay instantiable. Setting the flag on the descriptor
    makes the metaclass collect it, so a subclass that does not implement it
    raises `TypeError` at instantiation.

    :param func: The abstract property body.
    """
    prop = cached_property(func)
    prop.__isabstractmethod__ = True  # type: ignore[attr-defined]
    return prop


async def cancel_and_wait(*tasks: asyncio.Task[Any]) -> None:
    """Cancel `tasks`, wait for all of them to end, then raise the first error.

    The first error is that of the first task, in the order given, that ended
    with one. If the caller is cancelled while waiting, it keeps waiting until
    every task has ended, then raises its own `CancelledError` instead.

    :param tasks: The tasks to cancel.
    """
    for task in tasks:
        task.cancel()
    caller_cancel: asyncio.CancelledError | None = None
    while not all(task.done() for task in tasks):
        try:
            await asyncio.wait(tasks)
        except asyncio.CancelledError as cancel:
            caller_cancel = cancel
    # Retrieve every error, even when re-raising a cancel, so asyncio never logs
    # "Task exception was never retrieved"
    errors = [task.exception() for task in tasks if not task.cancelled()]
    first_error = next((error for error in errors if error is not None), None)
    if caller_cancel is not None:
        raise caller_cancel
    if first_error is not None:
        raise first_error


async def _gather_or_cancel_all(waits: Sequence[Awaitable[Any]]) -> list[Any]:
    """Await `waits` in parallel.

    If one raises, or this is cancelled, the rest are cancelled and waited for
    before the error propagates, so no wait outlives the call.
    """
    tasks = [asyncio.ensure_future(wait) for wait in waits]
    try:
        values = await asyncio.gather(*tasks)
    finally:
        await cancel_and_wait(*tasks)
    return values


async def _wait_for(coro: Awaitable[T], timeout: float | None, source: str) -> T:
    """Await `coro`, raising `TimeoutError(source)` if it takes over `timeout`."""
    try:
        async with asyncio.timeout(timeout):
            return await coro
    except TimeoutError as exc:
        raise TimeoutError(source) from exc


async def simulate_move(
    old_position: float,
    new_position: float,
    velocity: float,
    acceleration_time: float,
) -> AsyncGenerator[float, None]:
    """Yield positions at 10Hz along a trapezoidal velocity profile.

    :param old_position: Where the move starts.
    :param new_position: Where the move ends, always the last value yielded.
    :param velocity: Speed of the constant velocity section, 0 means instant.
    :param acceleration_time: Time taken to ramp up to (and down from) velocity.
    """
    if velocity == 0 or old_position == new_position:
        yield new_position
        return

    start = time.monotonic()
    acceleration_time = abs(acceleration_time)
    sign = np.sign(new_position - old_position)
    velocity = abs(velocity) * sign
    # The total distance to move
    total_distance = new_position - old_position
    # The ramp distance is the distance taken to ramp up (the same distance
    # is taken to ramp down). This is the area under the triangle of the
    # velocity ramp up (base * height / 2)
    ramp_distance = acceleration_time * velocity / 2
    if abs(ramp_distance * 2) >= abs(total_distance):
        # All time is ramp up and down, so recalculate the maximum velocity
        # we get to. We know the area under the ramp up triangle is half the
        # total distance, and we also know the ratio of velocity over
        # acceleration_time is the same as the ration of max_velocity over
        # ramp_time, so solve the simultaneous equations to get
        # max_velocity and ramp_time.
        max_velocity = np.sqrt(total_distance * velocity / acceleration_time) * sign
        ramp_time = total_distance / max_velocity
        # So move time is just the ramp up and ramp down with no constant
        # velocity section
        move_time = 2 * ramp_time
    else:
        # Middle segments of constant velocity
        max_velocity = velocity
        # Ramp up and down time is exactly the requested acceleration time
        ramp_time = acceleration_time
        # So move time is twice this, plus the time taken to move the
        # remaining distance at constant velocity
        move_time = ramp_time * 2 + (total_distance - ramp_distance * 2) / velocity
    # Make an array of relative update times at 10Hz intervals
    update_times = list(np.arange(0.1, move_time, 0.1, dtype=float))
    # With the end position appended
    if update_times and np.isclose(update_times[-1], move_time):
        update_times[-1] = move_time
    else:
        update_times.append(move_time)
    # Iterate through the update times, calculating new position for each
    for t in update_times:
        if t >= move_time:
            # Final update, exactly at the target
            position = new_position
        elif t <= ramp_time:
            # Ramp up phase, calculate area under the ramp up triangle
            current_velocity = t / ramp_time * max_velocity
            position = old_position + current_velocity * t / 2
        elif t >= move_time - ramp_time:
            # Ramp down phase, subtract area under the ramp down triangle
            time_left = move_time - t
            current_velocity = time_left / ramp_time * max_velocity
            position = new_position - current_velocity * time_left / 2
        else:
            # Constant velocity phase
            position = old_position + ramp_distance + (t - ramp_time) * max_velocity
        # Calculate how long to wait to get there
        relative_time = time.monotonic() - start
        await asyncio.sleep(t - relative_time)
        # Update the readback position
        yield position
