"""Keep command-line helpers launched by the private Windows runtime windowless."""

# Popen is also used by the editor's plug-ins and asset tools. Apply the default
# at their shared Win32 boundary, preserving redirected stdio and GUI windows.
import _winapi

_create_process = _winapi.CreateProcess


def _create_windowless_process(application, command, process_attrs, thread_attrs,
                               inherit, flags, environment, directory, startup):
    if not flags & (_winapi.CREATE_NEW_CONSOLE | _winapi.DETACHED_PROCESS):
        flags |= _winapi.CREATE_NO_WINDOW
    return _create_process(application, command, process_attrs, thread_attrs, inherit,
                           flags, environment, directory, startup)


_winapi.CreateProcess = _create_windowless_process
