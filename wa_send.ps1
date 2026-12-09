param(
    [Parameter(Mandatory=$true)][string]$Phone,
    [Parameter(Mandatory=$true)][string]$MessageB64,
    [int]$TimeoutSec = 18
)

Add-Type @"
using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Text;

public class WaNative {
    public delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] public static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] public static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern int GetWindowTextLengthW(IntPtr hWnd);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] public static extern int GetWindowTextW(IntPtr hWnd, StringBuilder lpString, int nMaxCount);
    [DllImport("user32.dll")] public static extern bool GetWindowRect(IntPtr hWnd, out RECT lpRect);
    [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] public static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] public static extern uint MapVirtualKeyW(uint uCode, uint uMapType);
    [DllImport("user32.dll", SetLastError = true)] public static extern uint SendInput(uint nInputs, INPUT[] pInputs, int cbSize);

    [StructLayout(LayoutKind.Sequential)]
    public struct RECT { public int Left, Top, Right, Bottom; }

    [StructLayout(LayoutKind.Sequential)]
    public struct MOUSEINPUT {
        public int dx, dy;
        public uint mouseData, dwFlags, time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct KEYBDINPUT {
        public ushort wVk, wScan;
        public uint dwFlags, time;
        public IntPtr dwExtraInfo;
    }

    [StructLayout(LayoutKind.Explicit)]
    public struct InputUnion {
        [FieldOffset(0)] public MOUSEINPUT mi;
        [FieldOffset(0)] public KEYBDINPUT ki;
    }

    [StructLayout(LayoutKind.Sequential)]
    public struct INPUT {
        public uint type;
        public InputUnion U;
    }

    public static IntPtr FindWhatsAppWindow() {
        IntPtr found = IntPtr.Zero;
        EnumWindows((hWnd, lParam) => {
            if (!IsWindowVisible(hWnd)) return true;

            RECT r;
            if (!GetWindowRect(hWnd, out r)) return true;
            if (!IsIconic(hWnd) && ((r.Right - r.Left) < 250 || (r.Bottom - r.Top) < 250)) return true;

            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (pid == 0) return true;

            string pname = "";
            try { pname = Process.GetProcessById((int)pid).ProcessName; } catch {}

            int len = GetWindowTextLengthW(hWnd);
            string title = "";
            if (len > 0) {
                var sb = new StringBuilder(len + 1);
                GetWindowTextW(hWnd, sb, sb.Capacity);
                title = sb.ToString();
            }

            bool isWaProc = pname.IndexOf("WhatsApp", StringComparison.OrdinalIgnoreCase) >= 0;
            bool isWaFrame = pname.Equals("ApplicationFrameHost", StringComparison.OrdinalIgnoreCase) &&
                             title.IndexOf("WhatsApp", StringComparison.OrdinalIgnoreCase) >= 0;

            if (isWaProc || isWaFrame) {
                found = hWnd;
                return false;
            }
            return true;
        }, IntPtr.Zero);
        return found;
    }

    public static bool IsWhatsAppForeground(IntPtr targetHwnd) {
        IntPtr fg = GetForegroundWindow();
        if (fg == IntPtr.Zero) return false;
        if (fg == targetHwnd) return true;

        uint fgPid, targetPid;
        GetWindowThreadProcessId(fg, out fgPid);
        GetWindowThreadProcessId(targetHwnd, out targetPid);
        return fgPid != 0 && fgPid == targetPid;
    }

    private static INPUT KeyEvent(ushort vk, bool keyUp) {
        ushort scan = (ushort)MapVirtualKeyW(vk, 0);
        return new INPUT {
            type = 1,
            U = new InputUnion {
                ki = new KEYBDINPUT {
                    wVk = vk,
                    wScan = scan,
                    dwFlags = keyUp ? 0x0002u : 0u,
                    time = 0,
                    dwExtraInfo = IntPtr.Zero
                }
            }
        };
    }

    public static void ForceFocus(IntPtr hWnd) {
        if (hWnd == IntPtr.Zero) return;
        IntPtr fg = GetForegroundWindow();
        uint dummy;
        uint fgTid = GetWindowThreadProcessId(fg, out dummy);
        uint curTid = GetCurrentThreadId();

        // Brief Alt tap unlocks SetForegroundWindow on Windows 11
        SendInput(2, new[] { KeyEvent(0x12, false), KeyEvent(0x12, true) }, Marshal.SizeOf(typeof(INPUT)));

        if (fgTid != 0 && fgTid != curTid) AttachThreadInput(curTid, fgTid, true);
        if (IsIconic(hWnd)) ShowWindow(hWnd, 9);
        BringWindowToTop(hWnd);
        SetForegroundWindow(hWnd);
        if (fgTid != 0 && fgTid != curTid) AttachThreadInput(curTid, fgTid, false);
    }

    public static void SendEnter() {
        int size = Marshal.SizeOf(typeof(INPUT));
        SendInput(1, new[] { KeyEvent(0x0D, false) }, size);
        System.Threading.Thread.Sleep(50);
        SendInput(1, new[] { KeyEvent(0x0D, true) }, size);
    }

    public static void SendCtrlEnter() {
        int size = Marshal.SizeOf(typeof(INPUT));
        SendInput(1, new[] { KeyEvent(0x11, false) }, size);
        System.Threading.Thread.Sleep(30);
        SendInput(1, new[] { KeyEvent(0x0D, false) }, size);
        System.Threading.Thread.Sleep(40);
        SendInput(1, new[] { KeyEvent(0x0D, true) }, size);
        System.Threading.Thread.Sleep(30);
        SendInput(1, new[] { KeyEvent(0x11, true) }, size);
    }
}
"@

$msg = [System.Text.Encoding]::UTF8.GetString([System.Convert]::FromBase64String($MessageB64))
$existingHwnd = [WaNative]::FindWhatsAppWindow()
$wasOpen = ($existingHwnd -ne [IntPtr]::Zero) -and (-not [WaNative]::IsIconic($existingHwnd))

$encoded = [System.Uri]::EscapeDataString($msg)
Start-Process "whatsapp://send?phone=$Phone&text=$encoded"

$deadline = (Get-Date).AddSeconds($TimeoutSec)
$hwnd = [IntPtr]::Zero
while ((Get-Date) -lt $deadline) {
    $hwnd = [WaNative]::FindWhatsAppWindow()
    if ($hwnd -ne [IntPtr]::Zero) { break }
    Start-Sleep -Milliseconds 250
}

if ($hwnd -eq [IntPtr]::Zero) {
    Write-Output "NO_WINDOW"
    exit 1
}

# Wait for WhatsApp to switch chats (3.5s if already visible) or wake from tray (7.0s)
Start-Sleep -Milliseconds $(if ($wasOpen) { 3500 } else { 7000 })

for ($i = 0; $i -lt 5; $i++) {
    [WaNative]::ForceFocus($hwnd)
    Start-Sleep -Milliseconds 200
    if ([WaNative]::IsWhatsAppForeground($hwnd)) { break }
}

if (-not [WaNative]::IsWhatsAppForeground($hwnd)) {
    Write-Output "FOCUS_FAILED"
    exit 2
}

Start-Sleep -Milliseconds 200
[WaNative]::SendEnter()
Start-Sleep -Milliseconds 250
[WaNative]::SendCtrlEnter()

Write-Output "SENT"
exit 0
