/*
 * Open-source Windows CNG RC4 implementation wrapper for Wine's bcrypt.dll.
 *
 * Wine's builtin bcrypt.dll (gnutls backend) currently returns
 * STATUS_NOT_SUPPORTED (0xC00000BB) for BCRYPT_RC4_ALGORITHM (L"RC4") in
 * BCryptEncrypt / BCryptDecrypt. Applications such as TikTok LIVE Studio
 * >= 1.41.2 (metasecml.dll) rely on CNG RC4 during SDK initialization, causing
 * a NULL dereference (0xC0000005) ~1-2 seconds after clicking Go LIVE.
 *
 * This lightweight MIT-licensed proxy implements standard RC4 (KSA + PRGA)
 * for L"RC4" handles and forwards every other CNG algorithm and export
 * directly to Wine's unmodified bcrypt.dll (loaded as bcrypt_wine.dll).
 *
 * License: MIT
 */

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
#include <string.h>
#include <wchar.h>

typedef LONG NTSTATUS;
typedef PVOID BCRYPT_ALG_HANDLE;
typedef PVOID BCRYPT_KEY_HANDLE;
typedef PVOID BCRYPT_HANDLE;

#ifndef STATUS_SUCCESS
#define STATUS_SUCCESS              ((NTSTATUS)0x00000000L)
#endif
#ifndef STATUS_INVALID_PARAMETER
#define STATUS_INVALID_PARAMETER    ((NTSTATUS)0xC000000DL)
#endif
#ifndef STATUS_NO_MEMORY
#define STATUS_NO_MEMORY            ((NTSTATUS)0xC0000017L)
#endif
#ifndef STATUS_BUFFER_TOO_SMALL
#define STATUS_BUFFER_TOO_SMALL     ((NTSTATUS)0xC0000023L)
#endif
#ifndef STATUS_NOT_SUPPORTED
#define STATUS_NOT_SUPPORTED        ((NTSTATUS)0xC00000BBL)
#endif

typedef struct {
    ULONG dwMinLength;
    ULONG dwMaxLength;
    ULONG dwIncrement;
} TTLS_BCRYPT_KEY_LENGTHS;

typedef struct {
    uint64_t magic;
    int kind; /* 1 = alg, 2 = key */
    uint8_t s[256];
    uint8_t i;
    uint8_t j;
    uint32_t key_bits;
} rc4_obj_t;

#define RC4_MAGIC 0x54544C5352433431ULL
#define MAX_RC4_HANDLES 1024

/* Embedded validation marker checked by ttls_ubuntu.bcrypt_fix */
__attribute__((used)) static const char g_ttls_bcrypt_marker[] = "TTLS_BCRYPT_RC4_PROXY_V1:bcrypt_wine.dll";

static CRITICAL_SECTION g_lock;
static rc4_obj_t *g_handles[MAX_RC4_HANDLES];
static HMODULE g_wine_bcrypt = NULL;

static int is_our_handle(PVOID h, int want_kind) {
    if (!h) return 0;
    int found = 0;
    EnterCriticalSection(&g_lock);
    for (int k = 0; k < MAX_RC4_HANDLES; k++) {
        if (g_handles[k] == (rc4_obj_t *)h && g_handles[k]->magic == RC4_MAGIC) {
            if (want_kind == 0 || g_handles[k]->kind == want_kind) {
                found = g_handles[k]->kind;
            }
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    return found;
}

static rc4_obj_t *alloc_handle(int kind) {
    rc4_obj_t *obj = (rc4_obj_t *)HeapAlloc(GetProcessHeap(), HEAP_ZERO_MEMORY, sizeof(rc4_obj_t));
    if (!obj) return NULL;
    obj->magic = RC4_MAGIC;
    obj->kind = kind;
    EnterCriticalSection(&g_lock);
    int placed = 0;
    for (int k = 0; k < MAX_RC4_HANDLES; k++) {
        if (!g_handles[k]) {
            g_handles[k] = obj;
            placed = 1;
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    if (!placed) {
        HeapFree(GetProcessHeap(), 0, obj);
        return NULL;
    }
    return obj;
}

static int free_handle(PVOID h, int want_kind) {
    if (!h) return 0;
    rc4_obj_t *found = NULL;
    EnterCriticalSection(&g_lock);
    for (int k = 0; k < MAX_RC4_HANDLES; k++) {
        if (g_handles[k] == (rc4_obj_t *)h && g_handles[k]->magic == RC4_MAGIC &&
            (want_kind == 0 || g_handles[k]->kind == want_kind)) {
            found = g_handles[k];
            g_handles[k] = NULL;
            break;
        }
    }
    LeaveCriticalSection(&g_lock);
    if (found) {
        SecureZeroMemory(found, sizeof(*found));
        HeapFree(GetProcessHeap(), 0, found);
        return 1;
    }
    return 0;
}

static void rc4_ksa(rc4_obj_t *ctx, const uint8_t *key, ULONG key_len) {
    for (int k = 0; k < 256; k++) ctx->s[k] = (uint8_t)k;
    uint8_t j = 0;
    if (key_len > 0) {
        for (int k = 0; k < 256; k++) {
            j = (uint8_t)(j + ctx->s[k] + key[k % key_len]);
            uint8_t tmp = ctx->s[k];
            ctx->s[k] = ctx->s[j];
            ctx->s[j] = tmp;
        }
    }
    ctx->i = 0;
    ctx->j = 0;
    ctx->key_bits = key_len * 8;
}

static void rc4_crypt(rc4_obj_t *ctx, const uint8_t *in, uint8_t *out, ULONG len) {
    uint8_t i = ctx->i;
    uint8_t j = ctx->j;
    uint8_t *s = ctx->s;
    for (ULONG n = 0; n < len; n++) {
        i = (uint8_t)(i + 1);
        j = (uint8_t)(j + s[i]);
        uint8_t tmp = s[i];
        s[i] = s[j];
        s[j] = tmp;
        uint8_t k = s[(uint8_t)(s[i] + s[j])];
        out[n] = in[n] ^ k;
    }
    ctx->i = i;
    ctx->j = j;
}

static void *get_orig_ptr(const char *name) {
    HMODULE mod = g_wine_bcrypt;
    if (!mod) {
        HMODULE loaded = LoadLibraryW(L"bcrypt_wine.dll");
        EnterCriticalSection(&g_lock);
        if (!g_wine_bcrypt) {
            g_wine_bcrypt = loaded;
        }
        mod = g_wine_bcrypt;
        LeaveCriticalSection(&g_lock);
    }
    return mod ? (void *)(uintptr_t)GetProcAddress(mod, name) : NULL;
}

typedef NTSTATUS (WINAPI *pBCryptOpenAlgorithmProvider)(BCRYPT_ALG_HANDLE*, LPCWSTR, LPCWSTR, ULONG);
typedef NTSTATUS (WINAPI *pBCryptCloseAlgorithmProvider)(BCRYPT_ALG_HANDLE, ULONG);
typedef NTSTATUS (WINAPI *pBCryptGetProperty)(BCRYPT_HANDLE, LPCWSTR, PUCHAR, ULONG, ULONG*, ULONG);
typedef NTSTATUS (WINAPI *pBCryptSetProperty)(BCRYPT_HANDLE, LPCWSTR, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *pBCryptGenerateSymmetricKey)(BCRYPT_ALG_HANDLE, BCRYPT_KEY_HANDLE*, PUCHAR, ULONG, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *pBCryptDuplicateKey)(BCRYPT_KEY_HANDLE, BCRYPT_KEY_HANDLE*, PUCHAR, ULONG, ULONG);
typedef NTSTATUS (WINAPI *pBCryptDestroyKey)(BCRYPT_KEY_HANDLE);
typedef NTSTATUS (WINAPI *pBCryptEncryptDecrypt)(BCRYPT_KEY_HANDLE, PUCHAR, ULONG, VOID*, PUCHAR, ULONG, PUCHAR, ULONG, ULONG*, ULONG);

NTSTATUS WINAPI hook_BCryptOpenAlgorithmProvider(
    BCRYPT_ALG_HANDLE *phAlgorithm, LPCWSTR pszAlgId, LPCWSTR pszImplementation, ULONG dwFlags) {
    if (pszAlgId && _wcsicmp(pszAlgId, L"RC4") == 0) {
        if (!phAlgorithm) return STATUS_INVALID_PARAMETER;
        rc4_obj_t *alg = alloc_handle(1);
        if (!alg) return STATUS_NO_MEMORY;
        *phAlgorithm = (BCRYPT_ALG_HANDLE)alg;
        return STATUS_SUCCESS;
    }
    pBCryptOpenAlgorithmProvider orig = (pBCryptOpenAlgorithmProvider)get_orig_ptr("BCryptOpenAlgorithmProvider");
    return orig ? orig(phAlgorithm, pszAlgId, pszImplementation, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptCloseAlgorithmProvider(BCRYPT_ALG_HANDLE hAlgorithm, ULONG dwFlags) {
    if (free_handle(hAlgorithm, 1)) return STATUS_SUCCESS;
    pBCryptCloseAlgorithmProvider orig = (pBCryptCloseAlgorithmProvider)get_orig_ptr("BCryptCloseAlgorithmProvider");
    return orig ? orig(hAlgorithm, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptGetProperty(
    BCRYPT_HANDLE hObject, LPCWSTR pszProperty, PUCHAR pbOutput, ULONG cbOutput, ULONG *pcbResult, ULONG dwFlags) {
    int kind = is_our_handle(hObject, 0);
    if (kind) {
        if (!pszProperty || !pcbResult) return STATUS_INVALID_PARAMETER;
        if (_wcsicmp(pszProperty, L"ObjectLength") == 0) {
            *pcbResult = sizeof(ULONG);
            if (!pbOutput) return STATUS_SUCCESS;
            if (cbOutput < sizeof(ULONG)) return STATUS_BUFFER_TOO_SMALL;
            *(ULONG *)pbOutput = (ULONG)sizeof(rc4_obj_t);
            return STATUS_SUCCESS;
        }
        if (_wcsicmp(pszProperty, L"BlockLength") == 0) {
            *pcbResult = sizeof(ULONG);
            if (!pbOutput) return STATUS_SUCCESS;
            if (cbOutput < sizeof(ULONG)) return STATUS_BUFFER_TOO_SMALL;
            *(ULONG *)pbOutput = 1;
            return STATUS_SUCCESS;
        }
        if (_wcsicmp(pszProperty, L"KeyLengths") == 0) {
            *pcbResult = sizeof(TTLS_BCRYPT_KEY_LENGTHS);
            if (!pbOutput) return STATUS_SUCCESS;
            if (cbOutput < sizeof(TTLS_BCRYPT_KEY_LENGTHS)) return STATUS_BUFFER_TOO_SMALL;
            TTLS_BCRYPT_KEY_LENGTHS kl = { 8, 2048, 8 };
            memcpy(pbOutput, &kl, sizeof(kl));
            return STATUS_SUCCESS;
        }
        if (_wcsicmp(pszProperty, L"KeyStrength") == 0 || _wcsicmp(pszProperty, L"KeyLength") == 0) {
            *pcbResult = sizeof(ULONG);
            if (!pbOutput) return STATUS_SUCCESS;
            if (cbOutput < sizeof(ULONG)) return STATUS_BUFFER_TOO_SMALL;
            *(ULONG *)pbOutput = ((rc4_obj_t *)hObject)->key_bits;
            return STATUS_SUCCESS;
        }
        if (_wcsicmp(pszProperty, L"AlgorithmName") == 0) {
            static const WCHAR name[] = L"RC4";
            *pcbResult = sizeof(name);
            if (!pbOutput) return STATUS_SUCCESS;
            if (cbOutput < sizeof(name)) return STATUS_BUFFER_TOO_SMALL;
            memcpy(pbOutput, name, sizeof(name));
            return STATUS_SUCCESS;
        }
        return STATUS_NOT_SUPPORTED;
    }
    pBCryptGetProperty orig = (pBCryptGetProperty)get_orig_ptr("BCryptGetProperty");
    return orig ? orig(hObject, pszProperty, pbOutput, cbOutput, pcbResult, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptSetProperty(
    BCRYPT_HANDLE hObject, LPCWSTR pszProperty, PUCHAR pbInput, ULONG cbInput, ULONG dwFlags) {
    if (is_our_handle(hObject, 0)) {
        return STATUS_SUCCESS;
    }
    pBCryptSetProperty orig = (pBCryptSetProperty)get_orig_ptr("BCryptSetProperty");
    return orig ? orig(hObject, pszProperty, pbInput, cbInput, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptGenerateSymmetricKey(
    BCRYPT_ALG_HANDLE hAlgorithm, BCRYPT_KEY_HANDLE *phKey,
    PUCHAR pbKeyObject, ULONG cbKeyObject, PUCHAR pbSecret, ULONG cbSecret, ULONG dwFlags) {
    if (is_our_handle(hAlgorithm, 1)) {
        if (!phKey || (!pbSecret && cbSecret > 0)) return STATUS_INVALID_PARAMETER;
        rc4_obj_t *key = alloc_handle(2);
        if (!key) return STATUS_NO_MEMORY;
        rc4_ksa(key, pbSecret, cbSecret);
        *phKey = (BCRYPT_KEY_HANDLE)key;
        return STATUS_SUCCESS;
    }
    pBCryptGenerateSymmetricKey orig = (pBCryptGenerateSymmetricKey)get_orig_ptr("BCryptGenerateSymmetricKey");
    return orig ? orig(hAlgorithm, phKey, pbKeyObject, cbKeyObject, pbSecret, cbSecret, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptDuplicateKey(
    BCRYPT_KEY_HANDLE hKey, BCRYPT_KEY_HANDLE *phNewKey, PUCHAR pbKeyObject, ULONG cbKeyObject, ULONG dwFlags) {
    if (is_our_handle(hKey, 2)) {
        if (!phNewKey) return STATUS_INVALID_PARAMETER;
        rc4_obj_t *copy = alloc_handle(2);
        if (!copy) return STATUS_NO_MEMORY;
        rc4_obj_t *src = (rc4_obj_t *)hKey;
        memcpy(copy->s, src->s, sizeof(copy->s));
        copy->i = src->i;
        copy->j = src->j;
        copy->key_bits = src->key_bits;
        *phNewKey = (BCRYPT_KEY_HANDLE)copy;
        return STATUS_SUCCESS;
    }
    pBCryptDuplicateKey orig = (pBCryptDuplicateKey)get_orig_ptr("BCryptDuplicateKey");
    return orig ? orig(hKey, phNewKey, pbKeyObject, cbKeyObject, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptDestroyKey(BCRYPT_KEY_HANDLE hKey) {
    if (free_handle(hKey, 2)) return STATUS_SUCCESS;
    pBCryptDestroyKey orig = (pBCryptDestroyKey)get_orig_ptr("BCryptDestroyKey");
    return orig ? orig(hKey) : STATUS_NOT_SUPPORTED;
}

static NTSTATUS rc4_do_crypt(
    BCRYPT_KEY_HANDLE hKey, PUCHAR pbInput, ULONG cbInput,
    PUCHAR pbOutput, ULONG cbOutput, ULONG *pcbResult) {
    if (!pcbResult) return STATUS_INVALID_PARAMETER;
    *pcbResult = cbInput;
    if (!pbOutput) return STATUS_SUCCESS;
    if (cbOutput < cbInput) return STATUS_BUFFER_TOO_SMALL;
    if (cbInput > 0 && !pbInput) return STATUS_INVALID_PARAMETER;
    if (cbInput > 0) rc4_crypt((rc4_obj_t *)hKey, pbInput, pbOutput, cbInput);
    return STATUS_SUCCESS;
}

NTSTATUS WINAPI hook_BCryptEncrypt(
    BCRYPT_KEY_HANDLE hKey, PUCHAR pbInput, ULONG cbInput, VOID *pPaddingInfo,
    PUCHAR pbIV, ULONG cbIV, PUCHAR pbOutput, ULONG cbOutput, ULONG *pcbResult, ULONG dwFlags) {
    if (is_our_handle(hKey, 2)) {
        return rc4_do_crypt(hKey, pbInput, cbInput, pbOutput, cbOutput, pcbResult);
    }
    pBCryptEncryptDecrypt orig = (pBCryptEncryptDecrypt)get_orig_ptr("BCryptEncrypt");
    return orig ? orig(hKey, pbInput, cbInput, pPaddingInfo, pbIV, cbIV, pbOutput, cbOutput, pcbResult, dwFlags) : STATUS_NOT_SUPPORTED;
}

NTSTATUS WINAPI hook_BCryptDecrypt(
    BCRYPT_KEY_HANDLE hKey, PUCHAR pbInput, ULONG cbInput, VOID *pPaddingInfo,
    PUCHAR pbIV, ULONG cbIV, PUCHAR pbOutput, ULONG cbOutput, ULONG *pcbResult, ULONG dwFlags) {
    if (is_our_handle(hKey, 2)) {
        return rc4_do_crypt(hKey, pbInput, cbInput, pbOutput, cbOutput, pcbResult);
    }
    pBCryptEncryptDecrypt orig = (pBCryptEncryptDecrypt)get_orig_ptr("BCryptDecrypt");
    return orig ? orig(hKey, pbInput, cbInput, pPaddingInfo, pbIV, cbIV, pbOutput, cbOutput, pcbResult, dwFlags) : STATUS_NOT_SUPPORTED;
}

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        InitializeCriticalSection(&g_lock);
        DisableThreadLibraryCalls(hinst);
    } else if (reason == DLL_PROCESS_DETACH) {
        DeleteCriticalSection(&g_lock);
    }
    return TRUE;
}
