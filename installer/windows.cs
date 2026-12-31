// What open.ps1 needs from Windows: finding a window, putting it somewhere, and pressing a key in it.
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;
using System.Text;

public static class Win {
  [StructLayout(LayoutKind.Sequential)] public struct Rect { public int Left, Top, Right, Bottom; }
  delegate bool Each(IntPtr h, IntPtr p);
  [DllImport("user32.dll")] static extern bool EnumWindows(Each f, IntPtr p);
  [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr h);
  [DllImport("user32.dll", CharSet = CharSet.Unicode)] static extern int GetClassName(IntPtr h, StringBuilder s, int n);
  [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr h, out uint pid);
  [DllImport("user32.dll")] static extern bool PostMessage(IntPtr h, uint m, IntPtr w, IntPtr l);
  [DllImport("user32.dll")] static extern bool ShowWindow(IntPtr h, int how);
  [DllImport("user32.dll")] static extern bool SetWindowPos(IntPtr h, IntPtr after, int x, int y, int w, int t, uint flags);
  [DllImport("user32.dll")] static extern bool SystemParametersInfo(uint what, uint n, out Rect r, uint flags);
  [DllImport("user32.dll")] public static extern bool SetProcessDPIAware();

  /// The visible windows of a program, by its name without ".exe".
  public static IntPtr[] Of(string program, string kind) {
    var found = new List<IntPtr>();
    EnumWindows((h, p) => {
      var s = new StringBuilder(99);
      GetClassName(h, s, 99);
      if (s.ToString() != kind || !IsWindowVisible(h)) return true;
      uint id; GetWindowThreadProcessId(h, out id);
      try { using (var o = System.Diagnostics.Process.GetProcessById((int)id)) if (o.ProcessName.Equals(program, StringComparison.OrdinalIgnoreCase)) found.Add(h); }
      catch (ArgumentException) { }  // it has just ended
      return true;
    }, IntPtr.Zero);
    return found.ToArray();
  }
  public static Rect WorkArea() { Rect r; SystemParametersInfo(0x30, 0, out r, 0); return r; }
  /// Not maximised any more, in front of the others.
  public static void Place(IntPtr h, int x, int y, int w, int t) { ShowWindow(h, 9); SetWindowPos(h, IntPtr.Zero, x, y, w, t, 0x40); }
  /// Goes to this window only, whatever the viewer is typing elsewhere.
  public static void Press(IntPtr h, int key, int scan, bool extended) {
    long l = 1 | ((long)scan << 16) | (extended ? 1L << 24 : 0);
    PostMessage(h, 0x100, (IntPtr)key, (IntPtr)l);
    PostMessage(h, 0x101, (IntPtr)key, (IntPtr)(l | 0xC0000000L));
  }
}
