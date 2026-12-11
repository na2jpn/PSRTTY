"""Active audio endpoints; ID matching by default, optional unique-name matching."""
from __future__ import annotations
from .i18n import tr
from collections import Counter
import ctypes
import hashlib
import sys


def wasapi_endpoint(sd, index):
    """Borrow PortAudio's IMMDevice; GetId memory is owned by COM task allocator.

    Keep this small adapter isolated: sounddevice._libname is private, but loads
    the SAME initialized PortAudio DLL used for playback, not another instance.
    """
    dll = ctypes.CDLL(sd._libname)
    get_device = dll.PaWasapi_GetIMMDevice
    get_device.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)]
    get_device.restype = ctypes.c_int
    ptr = ctypes.c_void_p()
    if get_device(index, ctypes.byref(ptr)) < 0 or not ptr.value:
        raise RuntimeError(tr('ui.55ceef53894c560a'))
    table = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    get_state = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong))(table[6])
    state = ctypes.c_ulong()
    if get_state(ptr, ctypes.byref(state)) < 0:
        raise RuntimeError(tr('ui.d35de36fe28b4649'))
    get_id = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(table[5])
    identifier = ctypes.c_void_p()
    if get_id(ptr, ctypes.byref(identifier)) < 0 or not identifier.value:
        raise RuntimeError(tr('ui.c70d7eb75a6edf00'))
    try:
        key = ctypes.wstring_at(identifier)
    finally:
        ole = ctypes.OleDLL('ole32')
        ole.CoTaskMemFree.argtypes = [ctypes.c_void_p]
        ole.CoTaskMemFree.restype = None
        ole.CoTaskMemFree(identifier)
    # IMMDevice pointer is borrowed from PortAudio: do not Release it.
    return key, state.value == 1


def enumerate_devices(sd, kind):
    if sd is None:
        return []
    devices, apis = sd.query_devices(), sd.query_hostapis()
    result, seen = [], set()
    for i, dev in enumerate(devices):
        if not dev.get(f'max_{kind}_channels', 0):
            continue
        name = str(dev['name'])
        api = apis[dev['hostapi']]['name']
        if sys.platform == 'win32':
            if api != 'Windows WASAPI':
                continue
            key, active = wasapi_endpoint(sd, i)
            if not active or (kind, key) in seen:
                continue
            seen.add((kind, key))
            choice = dict(backend='wasapi', id=key, kind=kind, name=name)
        else:
            choice = dict(
                backend=api,
                id=f'{api}:{i}:{name}',
                kind=kind,
                name=name,
                index=i,
            )
        result.append(dict(index=i, name=name, choice=choice))
    counts = Counter(row['name'] for row in result)
    for row in result:
        row['label'] = row['name']
        if sys.platform == 'win32':
            if counts[row['name']] > 1:
                tag = hashlib.sha256(row['choice']['id'].encode()).hexdigest()[:6]
                row['label'] += f' [{tag}]'
        else:
            row['label'] += f" [{row['choice']['backend']} #{row['index']}]"
    return result


def _default_device_index(sd, kind):
    default = getattr(getattr(sd, 'default', None), 'device', None)
    slot = 0 if kind == 'input' else 1
    try:
        index = default[slot]
        if isinstance(index, int) and index >= 0:
            return index
    except (TypeError, IndexError, KeyError):
        pass
    try:
        apis = sd.query_hostapis()
    except Exception:
        return None
    for api in apis:
        index = api.get(f'default_{kind}_device', -1)
        if isinstance(index, int) and index >= 0:
            return index
    return None


def identification_selection(selection, by_name=False):
    """Carry the Profile's policy with a primary IN/OUT selection, not globally."""
    if isinstance(selection, dict):
        selection = dict(selection)
        if by_name is True:
            selection['match_by_name'] = True
        else:
            selection.pop('match_by_name', None)
    return selection


def configure_identification(audio, by_name=False):
    """Keep saved Profile policy and primary selections consistent. Never use AUTO."""
    audio['identify_by_name'] = by_name is True
    for key in ('input_device', 'output_device'):
        audio[key] = identification_selection(audio.get(key, 'UNSET'), by_name)


def find_selected_device(rows, selection, kind):
    """Match only the requested direction/backend. Ambiguous names always fail."""
    if selection.get('match_by_name') is True:
        name = selection.get('name')
        matches = [row for row in rows if name and row['name'] == name
                   and row['choice'].get('backend') == selection.get('backend')
                   and row['choice'].get('kind') == selection.get('kind') == kind]
        if len(matches) > 1:
            raise ValueError(tr('audio.name_ambiguous').format(name=name))
        if matches:
            return matches[0]
    else:
        for row in rows:
            if all(row['choice'].get(k) == selection.get(k) for k in ('backend', 'id', 'kind')):
                return row
        if sys.platform != 'win32' and selection.get('id') == selection.get('name'):
            # Preserve the pre-existing non-Windows name-only migration.
            matches = [row for row in rows if row['name'] == selection.get('name')
                       and row['choice']['backend'] == selection.get('backend')]
            if len(matches) == 1:
                return matches[0]
    raise ValueError(tr('ui.cbc2252c7b35b0eb').format(name=selection.get('name', '')))


def resolve_device(sd, selection, kind):
    if selection == "UNSET":
        direction = "IN" if kind == "input" else "OUT"
        raise ValueError(f"Audio {direction}: {tr('ui.6213305916949e4c')}")
    if selection in (None, '', 'AUTO'):
        if sys.platform == 'win32':
            apis = sd.query_hostapis()
            for api in apis:
                if api['name'] == 'Windows WASAPI':
                    index = api[f'default_{kind}_device']
                    if index >= 0 and wasapi_endpoint(sd, index)[1]:
                        return index
            raise ValueError(tr('ui.d41d72820023fe55'))
        index = _default_device_index(sd, kind)
        if index is not None:
            return index
        return None
    if not isinstance(selection, dict):
        # Old numeric IDs cannot identify a device after USB/driver changes.
        if sys.platform == 'win32':
            raise ValueError(tr('ui.58bffeeed4b5fb81'))
        return int(selection)
    return find_selected_device(enumerate_devices(sd, kind), selection, kind)['index']
