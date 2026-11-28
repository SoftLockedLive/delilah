# What each platform allows

Status: reference for planning (28 Nov 2026). Linux (Hyprland) and Android
are the platforms being built; the others show what the operating system
would allow, so the design doesn't block them.

✓ works / can work  ·  ◐ partly, or needs a permission or setup  ·  ✗ not possible for an app

| Feature | Linux (Hyprland) | Linux (KDE/GNOME) | Windows | macOS | Android | iOS |
|---|---|---|---|---|---|---|
| "Hey Delilah" always listening | ✓ | ✓ | ✓ | ◐ mic permission, menu-bar app | ◐ foreground service + permanent notification; the low-power hotword chip is for built-in assistants only | ✗ no background listening for apps |
| Replace the system assistant / side button | – | – | ◐ hotkey only | ◐ hotkey only | ✓ default digital assistant app | ✗ Siri can't be replaced; Shortcuts / Action button only |
| Speech to text on device | ✓ Whisper (GPU fast) | ✓ | ✓ | ✓ | ✓ on-device recognizer, or a small model | ◐ Apple's recognizer |
| Her own voice (Kokoro) | ✓ | ✓ | ✓ | ✓ | ◐ heavy on a phone; system TTS offline | ◐ same |
| Control music (play/skip) | ✓ playerctl | ✓ playerctl | ✓ media keys | ✓ media keys | ✓ media key events | ◐ only the Music app |
| Volume and audio output | ✓ wpctl | ✓ | ✓ | ◐ output switching needs extra tools | ✓ volume; ✗ output switching | ✗ |
| Open / close / move windows | ✓ hyprctl | ◐ KWin scripts / GNOME extension | ✓ Win32 | ◐ Accessibility permission | ◐ open apps only | ◐ open apps via URL schemes |
| Workspaces / side-by-side | ✓ | ◐ | ◐ | ◐ | ✗ | ✗ |
| Type text / press keys | ✓ uinput (permission) | ✓ | ✓ | ◐ Accessibility permission | ✗ (Accessibility service only) | ✗ |
| Screenshot ("look at my screen") | ✓ grim | ◐ portal prompt | ✓ | ◐ Screen Recording permission | ◐ MediaProjection prompt each time | ✗ |
| Read notifications aloud | ✓ makoctl | ◐ per desktop | ◐ needs a notification listener | ✗ | ◐ notification-listener permission | ✗ |
| Show her on screen (HUD) | ✓ layer shell | ◐ layer shell on KDE; GNOME ✗ | ✓ overlay window | ✓ | ✓ overlay sheet (assistant) | ◐ in-app only |
| Lock screen use | – | – | – | – | ✓ (phone-only commands while locked) | ✗ |
| Send texts | ◐ through the phone (KDE Connect) | ◐ same | ◐ Phone Link | ◐ Messages (Apple) | ✓ SMS intent / with permission | ◐ user confirms each one |
| Timers / alarms | ✓ her own | ✓ | ✓ | ✓ | ✓ system alarm intents | ◐ Shortcuts |
| Calendar / school / email | ✓ planner provider | ✓ | ✓ | ✓ | ◐ via the PC, or a phone provider | ◐ |
| Detect "a game is running" | ✓ process list | ✓ | ✓ | ◐ | ✗ | ✗ |
| Claude Code integration | ✓ hooks + kitty | ✓ | ◐ terminal differs | ◐ | ✗ (via the PC) | ✗ |
| Works offline | ✓ local brain | ✓ | ✓ | ✓ | ◐ basics only (rules) | ◐ |

Notes:
- Everything marked ◐ for Linux KDE/GNOME is an adapter to write, not a
  redesign.
- iOS is the most limited platform: no background listening, no assistant
  replacement, no media control of other apps. A "Delilah" there would be an
  app you open, plus Shortcuts.
- The PC-side features (school, calendar, Claude, desktop control) reach the
  phone through pairing on any platform the phone app runs on.
