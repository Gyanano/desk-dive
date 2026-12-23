// Run the real low-level callback against synthetic data in this process.
// No system hook is installed and no keyboard events are sent to Windows.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <cstdio>
#include <vector>

static std::vector<WPARAM> notices;
static BOOL recordNotice(DWORD, UINT, WPARAM event, LPARAM) {
    notices.push_back(event);
    return TRUE;
}
static LRESULT endChain(HHOOK, int, WPARAM, LPARAM) { return 0; }
static SHORT modifierState(int) { return 0; }
#define PostThreadMessageW recordNotice
#define CallNextHookEx endChain
#define GetAsyncKeyState modifierState
#include "../native/driver.cpp"

int main() {
    int failures = 0;
    auto check = [&](const char* name, bool ok) {
        std::printf("{\"case\":\"%s\",\"passed\":%s}\n", name, ok ? "true" : "false");
        if (!ok) ++failures;
        d = {};
        d.quitKey = VK_F9;
        d.audioMode = 1;
        notices.clear();
    };
    auto key = [](DWORD vk, DWORD flags, bool down) {
        KBDLLHOOKSTRUCT k{};
        k.vkCode = vk;
        k.flags = flags;
        return keyboard(HC_ACTION, down ? WM_SYSKEYDOWN : WM_SYSKEYUP, reinterpret_cast<LPARAM>(&k));
    };
    d.quitKey = VK_F9;
    d.audioMode = 1;
    key(VK_LMENU, 0, true);
    key(VK_SPACE, LLKHF_ALTDOWN, true);
    key(VK_SPACE, LLKHF_ALTDOWN, true);
    key(VK_SPACE, LLKHF_ALTDOWN, false);
    key(VK_LMENU, 0, false);
    check("ptt", !d.quitting && notices == std::vector<WPARAM>{PttDown, PttUp});
    key(VK_F9, LLKHF_INJECTED, true);
    check("injected_quit_ignored", !d.quitting && notices.empty());
    key(VK_F9, LLKHF_ALTDOWN, true);
    key(VK_F9, 0, true); // repeat after Alt is released
    check("alt_quit_ignored", !d.quitting && notices.empty());
    key(VK_F9, 0, true);
    check("physical_quit", d.quitting && notices == std::vector<WPARAM>{Quit});
    d.lease = 3;
    key(VK_ESCAPE, 0, true);
    check("esc_revokes", !d.lease && notices == std::vector<WPARAM>{Event::Escape});
    d.confirmKey = VK_F7;
    d.lease = 4;
    d.paused = false;
    LRESULT swallowed = key(VK_F7, 0, true);
    check("f7_swallowed_during_lease", swallowed == 1);
    d.confirmKey = VK_F7;
    d.lease = 0;
    LRESULT passed = key(VK_F7, 0, true);
    check("f7_passthrough_when_idle", passed == 0);
    return failures;
}
