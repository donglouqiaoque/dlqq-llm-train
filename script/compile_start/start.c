/*
 * dlqq-llm - WebUI tray launcher
 *
 * This is the only user-facing entry point of the release package. It starts
 * the bundled Python interpreter with the WebUI entry script and keeps a tray
 * icon alive. There is no console window.
 *
 * Tray menu:
 *   Open WebUI    open the URL printed by the WebUI (includes the token)
 *   Open log      open .cache\launcher.log
 *   Open folder   open the installation directory
 *   Exit          stop the WebUI and all of its children
 *
 * Layout it accepts:
 *   release root:   <root>\start.exe
 *                   <root>\code\webui.py
 *                   <root>\.runtime\python\python.exe
 *   development:    <project>\.runtime\start.exe
 *                   <project>\code\webui.py
 *                   <project>\.runtime\python\python.exe
 *
 * The Python child is created without a console. Its stdout/stderr go to
 * <root>\.cache\launcher.log so startup errors are still diagnosable.
 *
 * RULE: keep this file ASCII-only. Non-ASCII menu text uses \u escapes.
 */

#define WIN32_LEAN_AND_MEAN
#ifndef _WIN32_WINNT
#define _WIN32_WINNT 0x0601
#endif

#include <windows.h>
#include <shellapi.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

#define BUF_CHARS      32768
#define LOG_READ_BYTES 65536
#define WM_TRAY_CALLBACK (WM_APP + 1)
#define WM_APP_OPEN      (WM_APP + 2)
#define IDM_OPEN  1001
#define IDM_LOG   1002
#define IDM_DIR   1003
#define IDM_EXIT  1004
#define TIMER_POLL 1
#define EXIT_LAYOUT 1

/* 鸫楼桥鹊AI大语言模型 */
#define APP_DISPLAY_NAME L"\u9E2B\u697C\u6865\u9E4AAI\u5927\u8BED\u8A00\u6A21\u578B"

static const wchar_t CLASS_NAME[] = L"DlqqLlmTrayWindow";

static HINSTANCE g_inst;
static HWND      g_hwnd;
static HANDLE    g_mutex;
static HANDLE    g_child;
static DWORD     g_child_pid;
static HICON     g_icon;
static BOOL      g_exiting;
static UINT      g_taskbar_created;
static wchar_t   g_root[MAX_PATH * 2];
static wchar_t   g_python[MAX_PATH * 2];
static wchar_t   g_script[MAX_PATH * 2];
static wchar_t   g_log[MAX_PATH * 2];
static wchar_t   g_url[4096];

static int is_file(const wchar_t *path)
{
    DWORD attr = GetFileAttributesW(path);
    return attr != INVALID_FILE_ATTRIBUTES &&
           (attr & FILE_ATTRIBUTE_DIRECTORY) == 0;
}

static void path_join(wchar_t *out, size_t out_chars,
                      const wchar_t *dir, const wchar_t *rel)
{
    _snwprintf(out, out_chars - 1, L"%ls\\%ls", dir, rel);
    out[out_chars - 1] = L'\0';
}

static void show_error(const wchar_t *text)
{
    MessageBoxW(NULL, text, L"dlqq-llm - cannot start",
                MB_OK | MB_ICONERROR);
}

static void append_arg(wchar_t *cmd, size_t cmd_chars, const wchar_t *arg)
{
    size_t used = wcslen(cmd);
    if (used + 4 >= cmd_chars) {
        return;
    }
    cmd[used++] = L' ';
    cmd[used++] = L'"';
    cmd[used] = L'\0';
    for (const wchar_t *p = arg; *p != L'\0'; ++p) {
        if (used + 2 >= cmd_chars) {
            break;
        }
        if (*p == L'"') {
            cmd[used++] = L'\\';
        }
        cmd[used++] = *p;
    }
    if (used + 2 < cmd_chars) {
        cmd[used++] = L'"';
    }
    cmd[used] = L'\0';
}

static int resolve_layout(void)
{
    wchar_t self[MAX_PATH * 2];
    wchar_t script[MAX_PATH * 2];
    wchar_t *slash;
    DWORD n;

    n = GetModuleFileNameW(NULL, self, MAX_PATH * 2);
    if (n == 0 || n >= MAX_PATH * 2) {
        show_error(L"Cannot resolve the launcher path.");
        return 0;
    }
    wcsncpy(g_root, self, MAX_PATH * 2 - 1);
    g_root[MAX_PATH * 2 - 1] = L'\0';
    slash = wcsrchr(g_root, L'\\');
    if (slash == NULL) {
        show_error(L"Cannot resolve the launcher directory.");
        return 0;
    }
    *slash = L'\0';

    /* Source development build: <project>\.runtime\start.exe. */
    path_join(script, MAX_PATH * 2, g_root, L"code\\webui.py");
    if (!is_file(script)) {
        wchar_t parent[MAX_PATH * 2];
        wchar_t parent_script[MAX_PATH * 2];
        wcsncpy(parent, g_root, MAX_PATH * 2 - 1);
        parent[MAX_PATH * 2 - 1] = L'\0';
        slash = wcsrchr(parent, L'\\');
        if (slash != NULL) {
            *slash = L'\0';
            path_join(parent_script, MAX_PATH * 2, parent,
                      L"code\\webui.py");
            if (is_file(parent_script)) {
                wcsncpy(g_root, parent, MAX_PATH * 2 - 1);
                g_root[MAX_PATH * 2 - 1] = L'\0';
            }
        }
    }

    path_join(g_script, MAX_PATH * 2, g_root, L"code\\webui.py");
    path_join(g_python, MAX_PATH * 2, g_root,
              L".runtime\\python\\python.exe");
    path_join(g_log, MAX_PATH * 2, g_root, L".cache\\launcher.log");

    if (!is_file(g_script)) {
        show_error(L"WebUI entry script not found: code\\webui.py");
        return 0;
    }
    if (!is_file(g_python)) {
        show_error(L"Bundled Python runtime not found: "
                   L".runtime\\python\\python.exe");
        return 0;
    }
    return 1;
}

static void read_log_url(void)
{
    HANDLE file;
    DWORD size;
    DWORD got;
    char *buffer;
    const char *needle = "http://127.0.0.1:";
    char *start;
    char *end;
    int count;
    int wide_count;

    if (g_url[0] != L'\0') {
        return;
    }
    file = CreateFileW(g_log, GENERIC_READ,
                       FILE_SHARE_READ | FILE_SHARE_WRITE,
                       NULL, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) {
        return;
    }
    size = GetFileSize(file, NULL);
    if (size == INVALID_FILE_SIZE) {
        CloseHandle(file);
        return;
    }
    if (size > LOG_READ_BYTES) {
        size = LOG_READ_BYTES;
    }
    buffer = (char *)malloc((size_t)size + 1);
    if (buffer == NULL) {
        CloseHandle(file);
        return;
    }
    if (!ReadFile(file, buffer, size, &got, NULL)) {
        free(buffer);
        CloseHandle(file);
        return;
    }
    buffer[got] = '\0';
    start = strstr(buffer, needle);
    if (start != NULL) {
        end = start;
        while (*end != '\0' && *end != '\r' && *end != '\n' &&
               *end != ' ' && *end != '\t' && *end != '"' &&
               *end != '\'') {
            ++end;
        }
        count = (int)(end - start);
        if (count > 0 && count < (int)(sizeof(g_url) / sizeof(g_url[0]))) {
            wide_count = MultiByteToWideChar(CP_UTF8, 0, start, count,
                                             g_url,
                                             (int)(sizeof(g_url) /
                                                   sizeof(g_url[0])) - 1);
            if (wide_count > 0) {
                g_url[wide_count] = L'\0';
            }
        }
    }
    free(buffer);
    CloseHandle(file);
}

static void open_webui(void)
{
    HINSTANCE result;
    const wchar_t *url;

    read_log_url();
    url = (g_url[0] != L'\0') ? g_url : L"http://127.0.0.1:49134/";
    result = ShellExecuteW(NULL, L"open", url, NULL, NULL, SW_SHOWNORMAL);
    if ((INT_PTR)result <= 32) {
        show_error(L"Cannot open the browser.");
    }
}

static void open_log(void)
{
    HINSTANCE result;

    if (!is_file(g_log)) {
        show_error(L"The launcher log does not exist yet.");
        return;
    }
    result = ShellExecuteW(NULL, L"open", g_log, NULL, NULL, SW_SHOWNORMAL);
    if ((INT_PTR)result <= 32) {
        show_error(L"Cannot open the launcher log.");
    }
}

static void open_folder(void)
{
    HINSTANCE result;

    result = ShellExecuteW(NULL, L"open", g_root, NULL, NULL, SW_SHOWNORMAL);
    if ((INT_PTR)result <= 32) {
        show_error(L"Cannot open the installation folder.");
    }
}

static int start_child(void)
{
    SECURITY_ATTRIBUTES sa;
    STARTUPINFOW si;
    PROCESS_INFORMATION pi;
    HANDLE nul;
    HANDLE log;
    static wchar_t cmd[BUF_CHARS];
    wchar_t *slash;
    int argc = 0;
    LPWSTR *argv;
    BOOL created;

    ZeroMemory(&sa, sizeof(sa));
    sa.nLength = sizeof(sa);
    sa.bInheritHandle = TRUE;

    slash = wcsrchr(g_log, L'\\');
    if (slash != NULL) {
        *slash = L'\0';
        if (!CreateDirectoryW(g_log, NULL) &&
                GetLastError() != ERROR_ALREADY_EXISTS) {
            *slash = L'\\';
            show_error(L"Cannot create the .cache directory.");
            return 0;
        }
        *slash = L'\\';
    }

    nul = CreateFileW(L"NUL", GENERIC_READ,
                      FILE_SHARE_READ | FILE_SHARE_WRITE,
                      &sa, OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    log = CreateFileW(g_log, GENERIC_WRITE,
                      FILE_SHARE_READ | FILE_SHARE_WRITE,
                      &sa, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (nul == INVALID_HANDLE_VALUE || log == INVALID_HANDLE_VALUE) {
        if (nul != INVALID_HANDLE_VALUE) CloseHandle(nul);
        if (log != INVALID_HANDLE_VALUE) CloseHandle(log);
        show_error(L"Cannot create the launcher log.");
        return 0;
    }

    SetEnvironmentVariableW(L"PYTHONUNBUFFERED", L"1");
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");
    SetEnvironmentVariableW(L"PYTHONNOUSERSITE", L"1");
    SetEnvironmentVariableW(L"PYTHONPATH", L"");
    SetEnvironmentVariableW(L"DLQQ_LAUNCHER", L"tray");

    _snwprintf(cmd, BUF_CHARS - 1, L"\"%ls\" -s -P \"%ls\"",
               g_python, g_script);
    cmd[BUF_CHARS - 1] = L'\0';
    argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (argv != NULL) {
        for (int i = 1; i < argc; ++i) {
            append_arg(cmd, BUF_CHARS, argv[i]);
        }
        LocalFree(argv);
    }

    ZeroMemory(&si, sizeof(si));
    ZeroMemory(&pi, sizeof(pi));
    si.cb = sizeof(si);
    si.dwFlags = STARTF_USESTDHANDLES;
    si.hStdInput = nul;
    si.hStdOutput = log;
    si.hStdError = log;

    SetCurrentDirectoryW(g_root);
    created = CreateProcessW(NULL, cmd, NULL, NULL, TRUE,
                             CREATE_NO_WINDOW | CREATE_NEW_PROCESS_GROUP,
                             NULL, g_root, &si, &pi);
    CloseHandle(nul);
    CloseHandle(log);
    if (!created) {
        wchar_t detail[512];
        _snwprintf(detail, 511,
                   L"Failed to start the bundled Python runtime "
                   L"(error %lu).\n\nLog:\n%ls",
                   GetLastError(), g_log);
        detail[511] = L'\0';
        show_error(detail);
        return 0;
    }
    g_child = pi.hProcess;
    g_child_pid = pi.dwProcessId;
    CloseHandle(pi.hThread);
    return 1;
}

static void stop_child(void)
{
    if (g_child == NULL) {
        return;
    }
    if (WaitForSingleObject(g_child, 0) == WAIT_TIMEOUT) {
        GenerateConsoleCtrlEvent(CTRL_BREAK_EVENT, g_child_pid);
        if (WaitForSingleObject(g_child, 3000) == WAIT_TIMEOUT) {
            TerminateProcess(g_child, 1);
            WaitForSingleObject(g_child, 2000);
        }
    }
    CloseHandle(g_child);
    g_child = NULL;
}

static int tray_add(void)
{
    NOTIFYICONDATAW nid;

    ZeroMemory(&nid, sizeof(nid));
    nid.cbSize = sizeof(nid);
    nid.hWnd = g_hwnd;
    nid.uID = 1;
    nid.uFlags = NIF_ICON | NIF_MESSAGE | NIF_TIP;
    nid.uCallbackMessage = WM_TRAY_CALLBACK;
    nid.hIcon = g_icon;
    wcsncpy(nid.szTip, APP_DISPLAY_NAME, 127);
    nid.szTip[127] = L'\0';
    return Shell_NotifyIconW(NIM_ADD, &nid) ? 1 : 0;
}

static void tray_remove(void)
{
    NOTIFYICONDATAW nid;

    ZeroMemory(&nid, sizeof(nid));
    nid.cbSize = sizeof(nid);
    nid.hWnd = g_hwnd;
    nid.uID = 1;
    Shell_NotifyIconW(NIM_DELETE, &nid);
}

static void show_menu(void)
{
    HMENU menu;
    POINT point;

    menu = CreatePopupMenu();
    if (menu == NULL) {
        return;
    }
    AppendMenuW(menu, MF_STRING, IDM_OPEN,
                L"\u6253\u5f00 WebUI");
    AppendMenuW(menu, MF_STRING, IDM_LOG,
                L"\u6253\u5f00\u65e5\u5fd7");
    AppendMenuW(menu, MF_STRING, IDM_DIR,
                L"\u6253\u5f00\u76ee\u5f55");
    AppendMenuW(menu, MF_SEPARATOR, 0, NULL);
    AppendMenuW(menu, MF_STRING, IDM_EXIT,
                L"\u9000\u51fa");

    GetCursorPos(&point);
    SetForegroundWindow(g_hwnd);
    TrackPopupMenu(menu, TPM_RIGHTBUTTON | TPM_BOTTOMALIGN |
                   TPM_LEFTALIGN, point.x, point.y, 0, g_hwnd, NULL);
    PostMessageW(g_hwnd, WM_NULL, 0, 0);
    DestroyMenu(menu);
}

static void request_exit(void)
{
    if (g_exiting) {
        return;
    }
    g_exiting = TRUE;
    KillTimer(g_hwnd, TIMER_POLL);
    tray_remove();
    stop_child();
    if (g_hwnd != NULL) {
        DestroyWindow(g_hwnd);
    }
}

static void poll_status(void)
{
    DWORD code = 0;

    read_log_url();
    if (g_exiting || g_child == NULL) {
        return;
    }
    if (!GetExitCodeProcess(g_child, &code) || code == STILL_ACTIVE) {
        return;
    }
    g_exiting = TRUE;
    KillTimer(g_hwnd, TIMER_POLL);
    tray_remove();
    {
        wchar_t message[2048];
        _snwprintf(message, 2047,
                   L"The WebUI process exited (code %lu).\n\n"
                   L"See the launcher log for details:\n%ls",
                   code, g_log);
        message[2047] = L'\0';
        MessageBoxW(NULL, message, APP_DISPLAY_NAME,
                    MB_OK | MB_ICONERROR);
    }
    PostQuitMessage(0);
}

static LRESULT CALLBACK WndProc(HWND hwnd, UINT msg,
                                WPARAM wparam, LPARAM lparam)
{
    switch (msg) {
    case WM_COMMAND:
        switch (LOWORD(wparam)) {
        case IDM_OPEN:
            open_webui();
            return 0;
        case IDM_LOG:
            open_log();
            return 0;
        case IDM_DIR:
            open_folder();
            return 0;
        case IDM_EXIT:
            request_exit();
            return 0;
        default:
            return 0;
        }
    case WM_TIMER:
        if (wparam == TIMER_POLL) {
            poll_status();
        }
        return 0;
    case WM_TRAY_CALLBACK:
        switch ((UINT)lparam) {
        case WM_LBUTTONUP:
        case WM_LBUTTONDBLCLK:
            open_webui();
            return 0;
        case WM_RBUTTONUP:
        case WM_CONTEXTMENU:
            show_menu();
            return 0;
        default:
            return 0;
        }
    case WM_APP_OPEN:
        open_webui();
        return 0;
    case WM_CLOSE:
        request_exit();
        return 0;
    case WM_QUERYENDSESSION:
        return TRUE;
    case WM_ENDSESSION:
        if (wparam) {
            request_exit();
        }
        return 0;
    case WM_DESTROY:
        tray_remove();
        PostQuitMessage(0);
        return 0;
    default:
        if (msg == g_taskbar_created) {
            tray_add();
        }
        return DefWindowProcW(hwnd, msg, wparam, lparam);
    }
}

int WINAPI WinMain(HINSTANCE hinst, HINSTANCE hprev,
                   LPSTR cmdline, int show)
{
    WNDCLASSEXW wc;
    MSG msg;

    (void)hprev;
    (void)cmdline;
    (void)show;
    g_inst = hinst;

    if (!resolve_layout()) {
        return EXIT_LAYOUT;
    }

    g_mutex = CreateMutexW(NULL, TRUE, L"Local\\dlqq-llm-webui-tray");
    if (g_mutex != NULL && GetLastError() == ERROR_ALREADY_EXISTS) {
        HWND existing = FindWindowW(CLASS_NAME, NULL);
        if (existing != NULL) {
            PostMessageW(existing, WM_APP_OPEN, 0, 0);
        }
        CloseHandle(g_mutex);
        return 0;
    }

    g_taskbar_created = RegisterWindowMessageW(L"TaskbarCreated");

    ZeroMemory(&wc, sizeof(wc));
    wc.cbSize = sizeof(wc);
    wc.lpfnWndProc = WndProc;
    wc.hInstance = hinst;
    wc.lpszClassName = CLASS_NAME;
    wc.hIcon = LoadIconW(hinst, MAKEINTRESOURCEW(1));
    if (wc.hIcon == NULL) {
        wc.hIcon = LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    }
    if (!RegisterClassExW(&wc)) {
        show_error(L"Cannot register the tray window class.");
        if (g_mutex != NULL) CloseHandle(g_mutex);
        return EXIT_LAYOUT;
    }

    g_hwnd = CreateWindowExW(0, CLASS_NAME, APP_DISPLAY_NAME,
                             WS_OVERLAPPEDWINDOW, 0, 0, 0, 0,
                             NULL, NULL, hinst, NULL);
    if (g_hwnd == NULL) {
        show_error(L"Cannot create the tray window.");
        if (g_mutex != NULL) CloseHandle(g_mutex);
        return EXIT_LAYOUT;
    }

    /*
     * The tray icon must come from the 256x256 frame, not from the
     * pre-rendered 16x16 frame. The ICO's small frames are soft; the shell
     * (and the MCP server's Java tray icon) scales the high-resolution image
     * down at display time, which stays much sharper.
     */
    g_icon = (HICON)LoadImageW(hinst, MAKEINTRESOURCEW(1), IMAGE_ICON,
                               256, 256, LR_DEFAULTCOLOR);
    if (g_icon == NULL) {
        g_icon = (HICON)LoadImageW(hinst, MAKEINTRESOURCEW(1), IMAGE_ICON,
                                   GetSystemMetrics(SM_CXSMICON),
                                   GetSystemMetrics(SM_CYSMICON),
                                   LR_DEFAULTCOLOR);
    }
    if (g_icon == NULL) {
        g_icon = LoadIconW(NULL, MAKEINTRESOURCEW(32512));
    }

    if (!start_child()) {
        DestroyWindow(g_hwnd);
        if (g_mutex != NULL) CloseHandle(g_mutex);
        return EXIT_LAYOUT;
    }
    if (!tray_add()) {
        show_error(L"Cannot add the tray icon.");
        request_exit();
        if (g_mutex != NULL) CloseHandle(g_mutex);
        return EXIT_LAYOUT;
    }
    SetTimer(g_hwnd, TIMER_POLL, 500, NULL);

    while (GetMessageW(&msg, NULL, 0, 0) > 0) {
        TranslateMessage(&msg);
        DispatchMessageW(&msg);
    }

    stop_child();
    tray_remove();
    if (g_mutex != NULL) {
        CloseHandle(g_mutex);
    }
    return 0;
}
