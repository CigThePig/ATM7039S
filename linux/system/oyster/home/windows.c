// SPDX-License-Identifier: (GPL-2.0+ OR MIT)
// Native Win32 preview. Same frame buffer and state machine, no media I/O.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <xinput.h>
#include "home.h"

static HWND window;
static ULONGLONG began, repeat_at, next_pad;
static int direction, held, scale = 1;
static WORD pad;
static DWORD(WINAPI *get_state)(DWORD, XINPUT_STATE *);
void set_light(int b) { ui.brightness = b; }
static void press(int k, int down)
{
	if (!down) {
		if (k == held)
			held = 0;
		return;
	}
	held = (k >= UP && k <= RIGHT) ? k : 0;
	repeat_at = GetTickCount64() + 400;
	direction = input(k);
	if (ui.request) {
		PostQuitMessage(0);
		return;
	}
	if (ui.still)
		direction = 0;
	if (direction)
		remember();
	draw();
	if (direction) {
		began = GetTickCount64();
		animate(direction, -1);
	}
	InvalidateRect(window, NULL, FALSE);
}
static void size_window(void)
{
	RECT r = {0, 0, 640 * scale, 480 * scale};
	AdjustWindowRect(&r, WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, FALSE);
	SetWindowPos(window, NULL, 0, 0, r.right - r.left, r.bottom - r.top, SWP_NOMOVE | SWP_NOZORDER);
}
static int keycode(WPARAM k)
{
	switch (k) {
	case VK_UP:
		return UP;
	case VK_DOWN:
		return DOWN;
	case VK_LEFT:
		return LEFT;
	case VK_RIGHT:
		return RIGHT;
	case VK_RETURN:
	case 'A':
		return OK;
	case VK_ESCAPE:
	case 'B':
		return BACK;
	case 'X':
		return FAVE;
	case 'Y':
		return EXTRA;
	case 'Q':
		return PREV;
	case 'E':
		return NEXT;
	case VK_SPACE:
		return START;
	case VK_TAB:
		return FILTER;
	case 'M':
		return QUICK;
	case VK_OEM_PLUS:
	case VK_OEM_MINUS:
		return VOLUME;
	default:
		return 0;
	}
}
static LRESULT CALLBACK event(HWND h, UINT msg, WPARAM w, LPARAM l)
{
	switch (msg) {
	case WM_PAINT: {
		PAINTSTRUCT ps;
		HDC dc = BeginPaint(h, &ps);
		BITMAPINFO bi = {0};
		bi.bmiHeader.biSize = sizeof(BITMAPINFOHEADER);
		bi.bmiHeader.biWidth = 640;
		bi.bmiHeader.biHeight = -480;
		bi.bmiHeader.biPlanes = 1;
		bi.bmiHeader.biBitCount = 32;
		StretchDIBits(dc, 0, 0, 640 * scale, 480 * scale, 0, 0, 640, 480, frame, &bi, DIB_RGB_COLORS,
			      SRCCOPY);
		EndPaint(h, &ps);
		return 0;
	}
	case WM_KILLFOCUS:
		held = 0;
		pad = 0;
		return 0;
	case WM_KEYDOWN:
	case WM_KEYUP:
		if (msg == WM_KEYDOWN && (l & (1L << 30)))
			return 0;
		if (msg == WM_KEYDOWN && w == VK_F2) {
			scale = 3 - scale;
			size_window();
		}
		if (keycode(w))
			press(keycode(w), msg == WM_KEYDOWN);
		return 0;
	case WM_DESTROY:
		PostQuitMessage(0);
		return 0;
	}
	return DefWindowProcA(h, msg, w, l);
}
static void controller(ULONGLONG now)
{
	if (!get_state || now < next_pad || GetForegroundWindow() != window)
		return;
	XINPUT_STATE state = {0};
	DWORD rc = get_state(0, &state);
	next_pad = now + (rc ? 1000 : 16);
	WORD buttons = rc ? 0 : state.Gamepad.wButtons;
	int keys[] = {UP,   DOWN, LEFT, RIGHT, START, FILTER, QUICK, QUICK,
		      PREV, NEXT, 0,	0,     OK,    BACK,   FAVE,  EXTRA};
	for (int i = 0; i < 16; i++)
		if (keys[i] && ((pad ^ buttons) & (1 << i)))
			press(keys[i], buttons & (1 << i));
	pad = buttons;
}
int WINAPI WinMain(HINSTANCE instance, HINSTANCE prev, LPSTR cmd, int show)
{
	(void)prev;
	(void)cmd;
	SetProcessDPIAware();
	WNDCLASSA wc = {0};
	wc.hInstance = instance;
	wc.lpfnWndProc = event;
	wc.lpszClassName = "OpenOyster";
	wc.hCursor = LoadCursor(NULL, IDC_ARROW);
	if (!RegisterClassA(&wc))
		return 1;
	window =
	    CreateWindowA(wc.lpszClassName, "OpenOyster  /  Preview     Q E  tabs     M  quick     F2  scale",
			  WS_CAPTION | WS_SYSMENU | WS_MINIMIZEBOX, CW_USEDEFAULT, CW_USEDEFAULT, 640, 480,
			  NULL, NULL, instance, NULL);
	if (!window)
		return 2;
	HMODULE dll = LoadLibraryExA("xinput1_4.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
	if (dll)
		get_state = (void *)GetProcAddress(dll, "XInputGetState");
	init(1);
	draw();
	size_window();
	ShowWindow(window, show);
	for (;;) {
		MSG m;
		while (PeekMessage(&m, NULL, 0, 0, PM_REMOVE)) {
			if (m.message == WM_QUIT)
				return 0;
			TranslateMessage(&m);
			DispatchMessage(&m);
		}
		ULONGLONG now = GetTickCount64();
		controller(now);
		if (held && now >= repeat_at) {
			press(held, 1);
			repeat_at = now + 120;
		}
		if (direction) {
			int elapsed = (int)(GetTickCount64() - began);
			animate(direction, elapsed);
			if (elapsed >= 160)
				direction = 0;
			InvalidateRect(window, NULL, FALSE);
		}
		MsgWaitForMultipleObjects(0, NULL, FALSE,
					  (direction || held) ? 15
					  : get_state	      ? 32
							      : INFINITE,
					  QS_ALLINPUT);
	}
}
