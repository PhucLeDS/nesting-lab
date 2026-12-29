// windows.h giả cho Linux: vừa đủ các hàm mà engine/src2 gọi, để cùng một mã nguồn dựng được trên cả hai hệ.
// engine/build.py thêm -Isrc2/linux khi dựng cho Linux, nên #include <windows.h> trong src2 trỏ vào file này.

#pragma once
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <ctime>
#include <string>
#include <unistd.h>
#include <vector>
#include <x86intrin.h>

// Giờ kiểu Windows: hai nửa của một số 64 bit, đơn vị 100 ns.
struct FILETIME {
    uint32_t dwLowDateTime, dwHighDateTime;
};

inline FILETIME ft_tu_100ns(uint64_t v) { return {(uint32_t)v, (uint32_t)(v >> 32)}; }

inline int GetCurrentProcess() { return 0; }

inline int GetCurrentThread() { return 0; }

constexpr int THREAD_PRIORITY_HIGHEST = 2, MOVEFILE_REPLACE_EXISTING = 1, CP_UTF8 = 65001;

// Linux: không đổi mức ưu tiên.
inline int SetThreadPriority(int, int) { return 1; }

inline void Sleep(unsigned ms) { usleep(ms * 1000); }

// Thoát ngay, không đợi các luồng, như trên Windows.
[[noreturn]] inline void TerminateProcess(int, int ma) { _exit(ma); }

// Chỉ có tổng giờ CPU của tiến trình: dồn hết vào "dung", "nhan" bằng 0. Nơi gọi chỉ dùng tổng của hai số.
inline int GetProcessTimes(int, FILETIME *a, FILETIME *b, FILETIME *nhan, FILETIME *dung) {
    timespec t;
    clock_gettime(CLOCK_PROCESS_CPUTIME_ID, &t);
    *a = *b = *nhan = FILETIME{0, 0};
    *dung = ft_tu_100ns((uint64_t)t.tv_sec * 10000000ull + t.tv_nsec / 100);
    return 1;
}

// Mốc 0 của Windows là năm 1601, sớm hơn mốc Unix 11644473600 giây.
inline void GetSystemTimePreciseAsFileTime(FILETIME *f) {
    timespec t;
    clock_gettime(CLOCK_REALTIME, &t);
    *f = ft_tu_100ns(((uint64_t)t.tv_sec + 11644473600ull) * 10000000ull + t.tv_nsec / 100);
}

// Chuỗi "rộng" ở đây chỉ là từng byte UTF-8 đặt vào một wchar_t, nên đường dẫn có dấu đi qua nguyên vẹn.
inline int MultiByteToWideChar(int, int, const char *s, int, wchar_t *w, int) {
    int n = 0;
    for (; s[n]; n++)
        if (w)
            w[n] = (unsigned char)s[n];
    if (w)
        w[n] = 0;
    return n + 1;
}

inline int WideCharToMultiByte(int, int, const wchar_t *w, int, char *s, int, void *, void *) {
    int n = 0;
    for (; w[n]; n++)
        if (s)
            s[n] = (char)w[n];
    if (s)
        s[n] = 0;
    return n + 1;
}

inline std::string hep(const wchar_t *w) {
    std::string s;
    for (; *w; w++)
        s += (char)*w;
    return s;
}

inline FILE *_wfopen(const wchar_t *f, const wchar_t *m) { return fopen(hep(f).c_str(), hep(m).c_str()); }

// rename thay cả file trong một lần, nơi đọc không thấy file dở dang.
inline int MoveFileExW(const wchar_t *a, const wchar_t *b, int) { return rename(hep(a).c_str(), hep(b).c_str()) == 0; }

inline wchar_t *GetCommandLineW() { return nullptr; }

// Lấy tham số dòng lệnh từ /proc/self/cmdline.
inline wchar_t **CommandLineToArgvW(wchar_t *, int *n) {
    static std::vector<std::vector<wchar_t>> a;
    static std::vector<wchar_t *> p;
    FILE *f = fopen("/proc/self/cmdline", "rb");
    std::vector<wchar_t> z;
    int c;
    while (f && (c = fgetc(f)) != EOF) {
        z.push_back((wchar_t)c);
        if (!c) {
            a.push_back(z);
            z.clear();
        }
    }
    if (f)
        fclose(f);
    for (auto &x : a)
        p.push_back(x.data());
    *n = (int)p.size();
    p.push_back(nullptr);
    return p.data();
}
