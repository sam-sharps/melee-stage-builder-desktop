#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <shlobj.h>
#include <strsafe.h>
#include <stdio.h>
#include <wchar.h>

#define PATH_CAP 32768
static const WCHAR title[] = L"Melee Stage Builder";
static WCHAR folder[PATH_CAP], game[PATH_CAP], profile[PATH_CAP], log_dir[PATH_CAP];
static WCHAR log_path[PATH_CAP], old_log[PATH_CAP], command[PATH_CAP];

static int report_error(const WCHAR *action, DWORD error)
{
    WCHAR reason[512] = L"", message[4096];
    FormatMessageW(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL,
                   error, 0, reason, ARRAYSIZE(reason), NULL);
    StringCchPrintfW(message, ARRAYSIZE(message), L"%ls\n\n%ls (Windows error %lu)\n\n%ls",
                     action, reason, error, log_path);
    MessageBoxW(NULL, message, title, MB_OK | MB_ICONERROR);
    return 1;
}

static BOOL join_path(WCHAR *dest, const WCHAR *base, const WCHAR *name)
{
    return SUCCEEDED(StringCchPrintfW(dest, PATH_CAP, L"%ls\\%ls", base, name));
}

static BOOL profile_path(void)
{
    DWORD count = GetEnvironmentVariableW(L"MELEE_USER_DIR", profile, PATH_CAP);
    if (count != 0) return count < PATH_CAP;
    WCHAR marker[PATH_CAP];
    if (!join_path(marker, folder, L"portable.txt")) return FALSE;
    DWORD attrs = GetFileAttributesW(marker);
    if (attrs != INVALID_FILE_ATTRIBUTES && !(attrs & FILE_ATTRIBUTE_DIRECTORY))
        return join_path(profile, folder, L"user");
    PWSTR app_data = NULL;
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_RoamingAppData, 0, NULL, &app_data))) return FALSE;
    BOOL success = join_path(profile, app_data, L"native-melee-stage-builder");
    CoTaskMemFree(app_data);
    return success;
}

static void log_event(HANDLE file, const char *event, DWORD value)
{
    SYSTEMTIME now;
    char line[160];
    GetSystemTime(&now);
    int length = snprintf(line, sizeof(line), "[%04u-%02u-%02u %02u:%02u:%02u UTC] %s %lu\r\n",
                          now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute,
                          now.wSecond, event, value);
    DWORD written;
    if (length > 0 && length < (int)sizeof(line))
        WriteFile(file, line, (DWORD)length, &written, NULL);
}

// Running the updater outside {app} allows Inno to replace both launchers in place.
static BOOL start_update_check(const WCHAR *args)
{
    static const WCHAR key[] =
        L"Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\{2F8A2D6E-11DF-4D6A-A900-68D029B8F32A}_is1";
    static WCHAR registered[PATH_CAP], source[PATH_CAP], runners[PATH_CAP], run_dir[PATH_CAP], helper[PATH_CAP];
    WCHAR checked[2];
    if (GetEnvironmentVariableW(L"MSB_LAUNCH_AFTER_UPDATE", checked, ARRAYSIZE(checked)) == 1 && checked[0] == L'1') {
        SetEnvironmentVariableW(L"MSB_LAUNCH_AFTER_UPDATE", NULL);
        return FALSE;
    }
    DWORD bytes = sizeof(registered);
    if (RegGetValueW(HKEY_CURRENT_USER, key, L"InstallLocation", RRF_RT_REG_SZ | RRF_SUBKEY_WOW6464KEY,
                     NULL, registered, &bytes) != ERROR_SUCCESS) return FALSE;
    size_t end = wcslen(registered);
    while (end && registered[end-1] == L'\\') registered[--end] = L'\0';
    if (_wcsicmp(registered,folder) || !join_path(source,folder,L"StageBuilderUpdate.exe")) return FALSE;
    PWSTR local = NULL;
    if (FAILED(SHGetKnownFolderPath(&FOLDERID_LocalAppData,0,NULL,&local))) return FALSE;
    BOOL ok = join_path(runners,local,L"Melee Stage Builder\\Updates\\runners");
    CoTaskMemFree(local);
    GUID guid;
    WCHAR name[40];
    if (!ok || FAILED(CoCreateGuid(&guid)) || !StringFromGUID2(&guid,name,ARRAYSIZE(name)) ||
        !join_path(run_dir,runners,name) || !join_path(helper,run_dir,L"StageBuilderUpdate.exe") ||
        SHCreateDirectoryExW(NULL,run_dir,NULL) != ERROR_SUCCESS) return FALSE;
    if (CopyFileW(source,helper,TRUE) &&
        SUCCEEDED(StringCchPrintfW(command,PATH_CAP,L"\"%ls\" \"%ls\" %lu %ls",helper,folder,GetCurrentProcessId(),args))) {
        STARTUPINFOW startup = {0}; startup.cb = sizeof(startup);
        PROCESS_INFORMATION child;
        if (CreateProcessW(helper,command,NULL,NULL,FALSE,CREATE_NO_WINDOW,NULL,run_dir,&startup,&child)) {
            CloseHandle(child.hThread); CloseHandle(child.hProcess);
            return TRUE;
        }
    }
    DeleteFileW(helper);
    RemoveDirectoryW(run_dir);
    return FALSE;
}

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, PWSTR args, int show)
{
    (void)instance; (void)previous; (void)show;
    DWORD length = GetModuleFileNameW(NULL, folder, PATH_CAP);
    WCHAR *slash = wcsrchr(folder, L'\\');
    if (!length || length >= PATH_CAP || !slash)
        return report_error(L"Could not locate the installation.", ERROR_BAD_PATHNAME);
    *slash = L'\0';
    if (!join_path(game, folder, L"melee.exe") || !profile_path() ||
        !join_path(log_dir, profile, L"Logs") || !join_path(log_path, log_dir, L"launcher.log") ||
        !join_path(old_log, log_dir, L"launcher.previous.log"))
        return report_error(L"Could not locate the player profile.", ERROR_BAD_PATHNAME);
    int dir_status = SHCreateDirectoryExW(NULL, log_dir, NULL);
    if (dir_status != ERROR_SUCCESS && dir_status != ERROR_ALREADY_EXISTS && dir_status != ERROR_FILE_EXISTS)
        return report_error(L"Could not create the log folder.", (DWORD)dir_status);
    if (!SetEnvironmentVariableW(L"MELEE_USER_DIR", profile))
        return report_error(L"Could not select the player profile.", GetLastError());

    if (start_update_check(args)) return 0;
    // The kernel releases this marker only after the last game launcher exits.
    HANDLE playing = CreateMutexW(NULL, FALSE, L"Local\\MeleeStageBuilder.Playing.2F8A2D6E");

    // Keep one previous log. A running game owns its file until it exits.
    WIN32_FILE_ATTRIBUTE_DATA attr;
    if (GetFileAttributesExW(log_path, GetFileExInfoStandard, &attr) &&
        (attr.nFileSizeHigh || attr.nFileSizeLow >= 4 * 1024 * 1024))
        MoveFileExW(log_path, old_log, MOVEFILE_REPLACE_EXISTING);
    SECURITY_ATTRIBUTES inherited = {sizeof(inherited), NULL, TRUE};
    HANDLE log = CreateFileW(log_path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                             &inherited, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (log == INVALID_HANDLE_VALUE)
        return report_error(L"Could not open the launcher log.", GetLastError());
    HANDLE input = CreateFileW(L"NUL", GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_WRITE,
                               &inherited, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (input == INVALID_HANDLE_VALUE)
        return report_error(L"Could not prepare the game process.", GetLastError());

    // Preserve Explorer's Unicode path and Windows argument quoting exactly.
    if (FAILED(StringCchPrintfW(command, PATH_CAP, L"\"%ls\" --no-card %ls", game, args)))
        return report_error(L"The selected file path is too long.", ERROR_FILENAME_EXCED_RANGE);
    STARTUPINFOW startup = {0};
    startup.cb = sizeof(startup);
    startup.dwFlags = STARTF_USESTDHANDLES;
    startup.hStdInput = input;
    startup.hStdOutput = log;
    startup.hStdError = log;
    PROCESS_INFORMATION child;
    if (!CreateProcessW(game, command, NULL, NULL, TRUE, CREATE_NO_WINDOW,
                        NULL, folder, &startup, &child)) {
        DWORD error = GetLastError();
        log_event(log, "Could not start game, Windows error", error);
        return report_error(L"Could not start Melee Stage Builder.", error);
    }
    CloseHandle(input);
    CloseHandle(child.hThread);
    log_event(log, "Started game PID", child.dwProcessId);
    WaitForSingleObject(child.hProcess, INFINITE);
    DWORD code = 1;
    GetExitCodeProcess(child.hProcess, &code);
    CloseHandle(child.hProcess);
    if (playing) CloseHandle(playing);
    log_event(log, "Game exit code", code);
    CloseHandle(log);
    if (code) {
        WCHAR message[4096];
        StringCchPrintfW(message, ARRAYSIZE(message),
                         L"The game closed with exit code %lu. The launcher log is at\n\n%ls", code, log_path);
        MessageBoxW(NULL, message, title, MB_OK | MB_ICONERROR);
    }
    return (int)code;
}
