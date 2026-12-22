from pathlib import Path
from unittest.mock import call

import bluesky.plan_stubs as bps
import numpy as np
import pytest
import yaml

from ophyd_async.core import (
    Device,
    DeviceSnapshot,
    Reference,
    Settings,
    SignalRW,
    StandardReadable,
    YamlSettingsProvider,
    get_mock,
    soft_signal_rw,
)
from ophyd_async.core import StandardReadableFormat as Format
from ophyd_async.plan_stubs import (
    apply_readable_formats,
    apply_settings,
    apply_settings_if_different,
    apply_snapshot,
    get_current_settings,
    retrieve_settings,
    retrieve_snapshot,
    store_settings,
    store_snapshot,
)
from ophyd_async.testing import (
    ExampleTable,
    OneOfEverythingDevice,
    ParentOfEverythingDevice,
)

TEST_DATA = Path(__file__).absolute().parent.parent / "test_data"


@pytest.fixture
async def parent_device() -> ParentOfEverythingDevice:
    device = ParentOfEverythingDevice("parent")
    await device.connect(mock=True)
    return device


@pytest.fixture
async def every_parent_device() -> OneOfEverythingDevice:
    device = OneOfEverythingDevice("parent")
    await device.connect(mock=True)
    return device


class _Mirror(StandardReadable):
    def __init__(self, name=""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.pitch = soft_signal_rw(float, 1.0)
        super().__init__(name=name)


class _Beamline(StandardReadable):
    def __init__(self, name=""):
        with self.add_children_as_readables(Format.CONFIG_SIGNAL):
            self.energy = soft_signal_rw(float, 7.0)
            self.temperature = soft_signal_rw(float, 20.0)
        with self.add_children_as_readables():
            self.mirror = _Mirror()
        super().__init__(name=name)


@pytest.fixture
def beamline() -> _Beamline:
    return _Beamline(name="beamline")


def _formats(device: _Beamline):
    return (
        list(device.get_readable_formats()),
        list(device.mirror.get_readable_formats()),
    )


async def test_get_current_settings(RE, parent_device: ParentOfEverythingDevice):
    expected_values = await parent_device.get_signal_values()

    def my_plan():
        current_settings = yield from get_current_settings(parent_device)
        assert dict(current_settings) == expected_values

    RE(my_plan())


async def test_get_current_config_settings(
    RE, every_parent_device: OneOfEverythingDevice
):
    expected_values = await every_parent_device.get_signal_values()

    def my_plan():
        current_settings = yield from get_current_settings(
            every_parent_device, only_config=True
        )
        current_settings = dict(current_settings)
        for key, value in current_settings.items():
            if isinstance(value, np.ndarray):
                assert np.array_equal(value, expected_values[key])
            else:
                assert value == expected_values[key]

    RE(my_plan())


async def test_store_snapshot(RE, parent_device: ParentOfEverythingDevice, tmp_path):
    provider = YamlSettingsProvider(tmp_path)

    def my_plan():
        yield from store_snapshot(provider, "test_file", parent_device)
        with open(tmp_path / "test_file.yaml") as actual_file:
            actual_data = yaml.safe_load(actual_file)
        with open(TEST_DATA / "test_yaml_save.yaml") as expected_file:
            expected_values = yaml.safe_load(expected_file)
        assert actual_data["version"] == 1
        assert actual_data["settings"] == expected_values

    RE(my_plan())


async def test_store_config_snapshot(
    RE, every_parent_device: OneOfEverythingDevice, tmp_path
):
    provider = YamlSettingsProvider(tmp_path)

    def my_plan():
        yield from store_snapshot(
            provider, "test_file", every_parent_device, only_config=True
        )
        with open(tmp_path / "test_file.yaml") as actual_file:
            actual_data = yaml.safe_load(actual_file)
        with open(TEST_DATA / "test_yaml_config_save.yaml") as expected_file:
            expected_values = yaml.safe_load(expected_file)
        # Every config signal is registered as a CONFIG_SIGNAL
        assert actual_data == {
            "version": 1,
            "settings": expected_values,
            "formats": dict.fromkeys(expected_values, "CONFIG_SIGNAL"),
        }

    RE(my_plan())


async def test_retrieve_and_apply_settings(RE, parent_device: ParentOfEverythingDevice):
    provider = YamlSettingsProvider(TEST_DATA)
    expected_values = await parent_device.get_signal_values()
    serialized_values = {}
    # Override the table to be the serialized version so it compares equal
    for sig, value in expected_values.items():
        if isinstance(value, ExampleTable):
            serialized_values[sig] = {
                k: pytest.approx(v) for k, v in value.model_dump().items()
            }
        else:
            serialized_values[sig] = pytest.approx(value)

    def my_plan():
        m = get_mock(parent_device)
        assert not m.mock_calls
        snapshot = yield from retrieve_snapshot(
            provider, "test_yaml_save", parent_device
        )
        # A file from before readable formats were stored leaves them alone
        assert snapshot.formats is None
        settings = snapshot.settings
        assert dict(settings) == serialized_values
        assert not m.mock_calls
        yield from apply_settings(settings)
        assert len(m.mock_calls) == 68
        m.reset_mock()
        assert not m.mock_calls
        yield from apply_settings_if_different(settings, apply_settings)
        assert not m.mock_calls
        yield from bps.abs_set(parent_device.sig_rw, "foo", wait=True)
        assert m.mock_calls == [call.sig_rw.put("foo")]
        m.reset_mock()
        yield from apply_settings_if_different(settings, apply_settings)
        assert m.mock_calls == [call.sig_rw.put("Top level SignalRW")]

    RE(my_plan())


async def test_retrieve_and_apply_config_settings(
    RE, every_parent_device: OneOfEverythingDevice
):
    provider = YamlSettingsProvider(TEST_DATA)
    expected_values = await every_parent_device.get_signal_values()
    serialized_values = {}
    # Override the table to be the serialized version so it compares equal
    for sig, value in expected_values.items():
        if isinstance(value, ExampleTable):
            serialized_values[sig] = {
                k: pytest.approx(v) for k, v in value.model_dump().items()
            }
        else:
            serialized_values[sig] = pytest.approx(value)

    def my_plan():
        m = get_mock(every_parent_device)
        snapshot = yield from retrieve_snapshot(
            provider, "test_yaml_config_save", every_parent_device
        )
        settings = snapshot.settings
        assert dict(settings) == serialized_values
        assert not m.mock_calls
        yield from apply_settings(settings)
        assert len(m.mock_calls) == 22
        m.reset_mock()
        assert not m.mock_calls
        yield from apply_settings_if_different(settings, apply_settings)
        assert not m.mock_calls
        yield from bps.abs_set(every_parent_device.a_str, "foo", wait=True)
        assert m.mock_calls == [call.a_str.put("foo")]
        m.reset_mock()
        yield from apply_settings_if_different(settings, apply_settings)
        assert m.mock_calls == [call.a_str.put("test_string")]

    RE(my_plan())


async def test_ignored_settings(RE, parent_device: ParentOfEverythingDevice):
    def my_plan():
        m = get_mock(parent_device)
        settings = Settings(
            parent_device, {parent_device.sig_rw: "foo", parent_device._sig_rw: None}
        )
        yield from apply_settings(settings)
        assert m.mock_calls == [call.sig_rw.put("foo")]

    RE(my_plan())


async def test_snapshot_round_trip_through_yaml(RE, beamline: _Beamline, tmp_path):
    provider = YamlSettingsProvider(tmp_path)
    constructed = _formats(beamline)

    def my_plan():
        # Switch to a technique that scans energy, drops temperature and hints
        # the nested mirror's pitch
        beamline.set_readable_format(beamline.energy, Format.HINTED_SIGNAL)
        beamline.set_readable_format(beamline.temperature, None)
        beamline.mirror.set_readable_format(beamline.mirror.pitch, Format.HINTED_SIGNAL)
        scanning = _formats(beamline)
        yield from bps.abs_set(beamline.energy, 9.0, wait=True)
        yield from store_snapshot(provider, "scan", beamline)

        # Every format is stored, and a removed default is stored as null
        assert (tmp_path / "scan.yaml").read_text() == (
            "version: 1\n"
            "settings:\n"
            "  energy: 9.0\n"
            "  mirror.pitch: 1.0\n"
            "  temperature: 20.0\n"
            "formats:\n"
            "  energy: HINTED_SIGNAL\n"
            "  mirror: CHILD\n"
            "  temperature: null\n"
            "  mirror:pitch: HINTED_SIGNAL\n"
        )

        # Back to how it was constructed
        yield from bps.abs_set(beamline.energy, 7.0, wait=True)
        beamline.reset_readable_formats()
        assert _formats(beamline) == constructed

        # Restores the values and the formats
        snapshot = yield from retrieve_snapshot(provider, "scan", beamline)
        yield from apply_snapshot(snapshot)
        assert (yield from bps.rd(beamline.energy)) == 9.0
        assert _formats(beamline) == scanning

    RE(my_plan())


async def test_snapshot_keeps_the_order_readables_were_added_in(
    RE, beamline: _Beamline, tmp_path
):
    provider = YamlSettingsProvider(tmp_path)
    # Added after construction, in an order that is not alphabetical
    zeta = soft_signal_rw(float, 1.0)
    alpha = soft_signal_rw(float, 2.0)
    setattr(beamline, "zeta", zeta)  # noqa: B010
    setattr(beamline, "alpha", alpha)  # noqa: B010
    beamline.set_readable_format(zeta, Format.HINTED_SIGNAL)
    beamline.set_readable_format(alpha, Format.HINTED_SIGNAL)
    added = beamline.hints

    def my_plan():
        yield from store_snapshot(provider, "added", beamline)
        beamline.reset_readable_formats()
        snapshot = yield from retrieve_snapshot(provider, "added", beamline)
        yield from apply_readable_formats(snapshot.device, snapshot.formats)

    RE(my_plan())

    assert beamline.hints == added
    assert added.get("fields", [])[-2:] == ["beamline-zeta", "beamline-alpha"]


@pytest.mark.parametrize(
    "formats, expected",
    [
        # An older file that does not mention a child, or a whole StandardReadable,
        # leaves it at its construction default
        (
            "{}",
            lambda b: (
                [
                    (b.energy, Format.CONFIG_SIGNAL),
                    (b.temperature, Format.CONFIG_SIGNAL),
                    (b.mirror, Format.CHILD),
                ],
                [(b.mirror.pitch, Format.CONFIG_SIGNAL)],
            ),
        ),
        (
            "{energy: HINTED_SIGNAL}",
            lambda b: (
                [
                    (b.energy, Format.HINTED_SIGNAL),
                    (b.temperature, Format.CONFIG_SIGNAL),
                    (b.mirror, Format.CHILD),
                ],
                [(b.mirror.pitch, Format.CONFIG_SIGNAL)],
            ),
        ),
        # null removes a default, and the rest of the file is still applied
        (
            "{temperature: null, 'mirror:pitch': HINTED_SIGNAL}",
            lambda b: (
                [(b.energy, Format.CONFIG_SIGNAL), (b.mirror, Format.CHILD)],
                [(b.mirror.pitch, Format.HINTED_SIGNAL)],
            ),
        ),
    ],
)
async def test_apply_readable_formats_keeps_defaults_for_what_the_file_omits(
    RE, beamline: _Beamline, tmp_path, formats, expected
):
    provider = YamlSettingsProvider(tmp_path)
    (tmp_path / "older.yaml").write_text(_snapshot_text(formats=formats))
    # Changes to be undone, including in a StandardReadable the file never mentions
    beamline.set_readable_format(beamline.energy, Format.UNCACHED_SIGNAL)
    beamline.set_readable_format(beamline.temperature, None)
    beamline.mirror.set_readable_format(beamline.mirror.pitch, None)

    def my_plan():
        snapshot = yield from retrieve_snapshot(provider, "older", beamline)
        yield from apply_readable_formats(snapshot.device, snapshot.formats)

    RE(my_plan())

    assert _formats(beamline) == expected(beamline)


async def test_apply_snapshot_applies_the_settings_with_the_given_plan(
    RE, beamline: _Beamline, tmp_path
):
    provider = YamlSettingsProvider(tmp_path)
    applied = []

    def my_apply_settings(settings):
        applied.append(dict(settings.items()))
        yield from bps.null()

    def my_plan():
        beamline.set_readable_format(beamline.temperature, None)
        yield from store_snapshot(provider, "scan", beamline)
        beamline.reset_readable_formats()
        snapshot = yield from retrieve_snapshot(provider, "scan", beamline)
        yield from apply_snapshot(snapshot, apply_settings_plan=my_apply_settings)

    RE(my_plan())

    assert [sig.name for sig in applied[0]] == [
        "beamline-energy",
        "beamline-mirror-pitch",
        "beamline-temperature",
    ]
    assert _formats(beamline)[0] == [
        (beamline.energy, Format.CONFIG_SIGNAL),
        (beamline.mirror, Format.CHILD),
    ]


async def test_only_config_applies_and_retrieves_just_the_config_signals(
    RE, beamline: _Beamline, tmp_path
):
    provider = YamlSettingsProvider(tmp_path)
    # Energy is not a config signal once hinted, and the snapshot records that
    beamline.set_readable_format(beamline.energy, Format.HINTED_SIGNAL)

    def my_plan():
        yield from store_snapshot(provider, "all", beamline)
        yield from bps.abs_set(beamline.energy, 1.0, wait=True)
        yield from bps.abs_set(beamline.temperature, 2.0, wait=True)

        with pytest.warns(DeprecationWarning):
            retrieved = yield from retrieve_settings(
                provider, "all", beamline, only_config=True
            )
        assert dict(retrieved) == {
            beamline.temperature: 20.0,
            beamline.mirror.pitch: 1.0,
        }

        beamline.reset_readable_formats()
        snapshot = yield from retrieve_snapshot(provider, "all", beamline)
        yield from apply_snapshot(snapshot, only_config=True)
        # Energy is hinted again, so it is left as it was
        assert (yield from bps.rd(beamline.energy)) == 1.0
        assert (yield from bps.rd(beamline.temperature)) == 20.0

    RE(my_plan())


async def test_only_config_finds_only_registered_readables_in_the_tree(RE):
    class Plugin(StandardReadable):
        def __init__(self):
            with self.add_children_as_readables(Format.CONFIG_SIGNAL):
                self.enable = soft_signal_rw(bool, False)
            super().__init__()

    outsider = soft_signal_rw(int, 0, name="outsider")

    class Detector(StandardReadable):
        def __init__(self):
            # Not registered as a readable, so not in the readable tree
            self.plugin = Plugin()
            self.outsider_ref = Reference(outsider)
            with self.add_children_as_readables(Format.CONFIG_SIGNAL):
                self.exposure = soft_signal_rw(float, 0.1)
            # The outsider is registered, but is not in this tree to be found
            self.set_readable_format(outsider, Format.CONFIG_SIGNAL)
            super().__init__()

    detector = Detector()

    def my_plan():
        all_settings = yield from get_current_settings(detector)
        config = yield from get_current_settings(detector, only_config=True)
        assert set(config) <= set(all_settings)
        assert set(config) == {detector.exposure}

    RE(my_plan())


async def test_only_config_finds_the_readables_below_a_plain_device(RE):
    class Plugin(StandardReadable):
        def __init__(self):
            with self.add_children_as_readables(Format.CONFIG_SIGNAL):
                self.enable = soft_signal_rw(bool, False)
            self.other = soft_signal_rw(int, 0)
            super().__init__()

    class Composite(Device):
        def __init__(self):
            self.plugin = Plugin()
            super().__init__()

    composite = Composite()

    def my_plan():
        config = yield from get_current_settings(composite, only_config=True)
        assert set(config) == {composite.plugin.enable}

    RE(my_plan())


def test_apply_readable_formats_resets_a_tree_under_a_plain_device(RE):
    root = Device(name="root")
    root.beamline = beamline = _Beamline()
    beamline.set_readable_format(beamline.energy, None)

    RE(apply_readable_formats(root, {}))

    assert _formats(beamline) == (
        [
            (beamline.energy, Format.CONFIG_SIGNAL),
            (beamline.temperature, Format.CONFIG_SIGNAL),
            (beamline.mirror, Format.CHILD),
        ],
        [(beamline.mirror.pitch, Format.CONFIG_SIGNAL)],
    )


def test_apply_readable_formats_removing_a_non_signal_is_not_an_error(
    RE, beamline: _Beamline
):
    RE(apply_readable_formats(beamline, {beamline: {beamline.mirror: None}}))

    assert [child for child, _ in beamline.get_readable_formats()] == [
        beamline.energy,
        beamline.temperature,
    ]


def test_apply_no_readable_formats_leaves_them_alone(RE, beamline: _Beamline):
    beamline.set_readable_format(beamline.energy, Format.HINTED_SIGNAL)
    before = _formats(beamline)

    RE(apply_readable_formats(beamline, None))

    assert _formats(beamline) == before


def _snapshot_text(settings: str = "{}", formats: str = "{}") -> str:
    return f"version: 1\nsettings: {settings}\nformats: {formats}\n"


@pytest.mark.parametrize(
    "text, error, message",
    [
        (
            "energy: 3.0\nenergyy: 4.0\n",
            NameError,
            r"Unknown signal names \['energyy'\]",
        ),
        (
            _snapshot_text(settings="{energy: 3.0, energyy: 4.0}"),
            NameError,
            r"Unknown signal names \['energyy'\]",
        ),
        (
            _snapshot_text(formats="{nope: CHILD}"),
            NameError,
            r"Unknown readable format paths \[\('', 'nope'\)\]",
        ),
        (
            _snapshot_text(formats="{'mirror:nope': CHILD}"),
            NameError,
            r"Unknown readable format paths \[\('mirror', 'nope'\)\]",
        ),
        (
            _snapshot_text(formats="{'nope:energy': CHILD}"),
            NameError,
            r"Unknown readable format paths \[\('nope', 'energy'\)\]",
        ),
        # The owner is a SignalRW, not a StandardReadable
        (
            _snapshot_text(formats="{'energy:x': CHILD}"),
            NameError,
            r"owners that are not a StandardReadable \['energy'\]",
        ),
        # Every bad path is reported, not just the first
        (
            _snapshot_text(formats="{gone: CHILD, 'nope:x': CHILD, 'energy:x': CHILD}"),
            NameError,
            r"Unknown readable format paths \[\('', 'gone'\), \('nope', 'x'\)\]; "
            r".*\['energy'\]",
        ),
        (
            _snapshot_text(formats="{energy: NOT_A_FORMAT}"),
            ValueError,
            "NOT_A_FORMAT",
        ),
        ("version: 2\n", ValueError, "'bad' has unknown version 2"),
    ],
)
async def test_retrieve_snapshot_with_bad_contents_raises_before_anything_is_written(
    RE, beamline: _Beamline, tmp_path, text, error, message
):
    provider = YamlSettingsProvider(tmp_path)
    (tmp_path / "bad.yaml").write_text(text)
    beamline.set_readable_format(beamline.energy, Format.HINTED_SIGNAL)
    before = _formats(beamline)

    def my_plan():
        with pytest.raises(error, match=message):
            yield from retrieve_snapshot(provider, "bad", beamline)

    RE(my_plan())
    # Neither the value nor the formats were touched
    assert await beamline.energy.get_value() == 7.0
    assert _formats(beamline) == before


@pytest.mark.parametrize(
    "formats, expected",
    [
        (None, lambda b: None),
        ({}, lambda b: {}),
        (
            {
                ("", "energy"): Format.HINTED_SIGNAL,
                ("mirror", "pitch"): Format.CONFIG_SIGNAL,
                ("", "temperature"): None,
            },
            lambda b: {
                b: {b.energy: Format.HINTED_SIGNAL, b.temperature: None},
                b.mirror: {b.mirror.pitch: Format.CONFIG_SIGNAL},
            },
        ),
    ],
)
def test_snapshot_formats_resolve_against_the_device(
    beamline: _Beamline, formats, expected
):
    assert DeviceSnapshot(beamline, {}, formats).formats == expected(beamline)


def test_snapshot_views_are_copies(beamline: _Beamline):
    values = {"energy": 3.0}
    formats = {("", "energy"): Format.HINTED_SIGNAL}
    snapshot = DeviceSnapshot(beamline, values, formats)
    snapshot.settings[beamline.energy] = 99.0
    snapshot.formats[beamline][beamline.energy] = Format.CHILD  # type: ignore
    values["energy"] = 5.0
    formats[("", "energy")] = Format.CHILD
    assert snapshot.settings == {beamline.energy: 3.0}
    assert snapshot.formats == {beamline: {beamline.energy: Format.HINTED_SIGNAL}}


async def test_store_snapshot_only_config_still_stores_formats(RE, tmp_path):
    provider = YamlSettingsProvider(tmp_path)
    device = StandardReadable(name="dev")
    device.config = config = soft_signal_rw(float, 1.0)
    device.other = other = soft_signal_rw(float, 2.0)
    device.set_readable_format(config, Format.CONFIG_SIGNAL)
    device.set_readable_format(other, Format.HINTED_SIGNAL)

    def my_plan():
        yield from store_snapshot(provider, "config", device, only_config=True)
        with open(tmp_path / "config.yaml") as f:
            assert yaml.safe_load(f) == {
                "version": 1,
                "settings": {"config": 1.0},
                "formats": {"config": "CONFIG_SIGNAL", "other": "HINTED_SIGNAL"},
            }

    RE(my_plan())


class _WithOutsider(StandardReadable):
    """Registers a signal it does not own, as dodal does with a Reference."""

    def __init__(self, outsider: SignalRW, name=""):
        self.sig = soft_signal_rw(float, 1.0)
        self.set_readable_format(self.sig, Format.CONFIG_SIGNAL)
        self.set_readable_format(outsider, Format.CONFIG_SIGNAL)
        super().__init__(name=name)


async def test_snapshot_skips_a_readable_outside_the_tree_and_apply_restores_it(
    RE, tmp_path
):
    """A child registered from outside the tree has no path to store it against.

    See https://github.com/bluesky/ophyd-async/issues/1402.
    """
    provider = YamlSettingsProvider(tmp_path)
    outsider = soft_signal_rw(float, 2.0, name="outsider")
    # Registering it during construction does not warn
    device = _WithOutsider(outsider, name="dev")
    constructed = list(device.get_readable_formats())

    def my_plan():
        yield from store_snapshot(provider, "outsider", device)
        with open(tmp_path / "outsider.yaml") as f:
            assert yaml.safe_load(f) == {
                "version": 1,
                "settings": {"sig": 1.0},
                "formats": {"sig": "CONFIG_SIGNAL"},
            }
        with pytest.warns(UserWarning, match="dev: outsider is not within dev"):
            device.set_readable_format(outsider, Format.HINTED_SIGNAL)
        snapshot = yield from retrieve_snapshot(provider, "outsider", device)
        yield from apply_readable_formats(snapshot.device, snapshot.formats)
        # The reset puts it back to the format it was constructed with
        assert list(device.get_readable_formats()) == constructed

    RE(my_plan())


@pytest.mark.parametrize("deprecated", ["store_settings", "retrieve_settings"])
async def test_deprecated_settings_stubs_warn_and_still_work(
    RE, beamline: _Beamline, tmp_path, deprecated
):
    provider = YamlSettingsProvider(tmp_path)
    (tmp_path / "old.yaml").write_text(
        _snapshot_text(settings="{energy: 3.0}", formats="{energy: HINTED_SIGNAL}")
    )

    def my_plan():
        if deprecated == "store_settings":
            with pytest.warns(DeprecationWarning, match="store_snapshot"):
                yield from store_settings(provider, "new", beamline)
            # Delegates to store_snapshot, so the formats are stored too
            with open(tmp_path / "new.yaml") as f:
                stored = yaml.safe_load(f)
            assert stored["settings"]["energy"] == 7.0
            assert stored["formats"]["energy"] == "CONFIG_SIGNAL"
        else:
            with pytest.warns(DeprecationWarning, match="retrieve_snapshot"):
                settings = yield from retrieve_settings(provider, "old", beamline)
            # The formats are ignored
            assert dict(settings) == {beamline.energy: 3.0}

    RE(my_plan())


@pytest.mark.parametrize("deprecated", ["store_settings", "retrieve_settings"])
async def test_deprecated_settings_stubs_warn_at_the_call_site(
    RE, beamline: _Beamline, tmp_path, deprecated
):
    provider = YamlSettingsProvider(tmp_path)
    (tmp_path / "old.yaml").write_text(_snapshot_text())
    stub = store_settings if deprecated == "store_settings" else retrieve_settings
    name = "new" if deprecated == "store_settings" else "old"

    # The warning is given when the plan is made, not when the RunEngine runs it
    with pytest.warns(DeprecationWarning) as record:
        plan = stub(provider, name, beamline)
    RE(plan)

    assert [w.filename for w in record] == [__file__]
