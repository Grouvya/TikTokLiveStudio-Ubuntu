/*
 * mfh264enc.cpp — Open-source Windows Media Foundation H.264 Encoder MFT
 * (CLSID_MSH264EncoderMFT) backed by Cisco OpenH264 (BSD-2-Clause).
 *
 * Why this exists:
 *   GE-Proton11 / Wine's winedmo.dll currently implements only decoding and
 *   leaves CLSID_MSH264EncoderMFT (mfh264enc.dll) as a stub that succeeds on
 *   IMFTransform::SetOutputType/SetInputType and then fails ProcessInput and
 *   ProcessOutput with MF_E_TRANSFORM_TYPE_NOT_SET.
 *
 *   TikTok LIVE Studio's MediaSDK_Server.exe uses FFmpeg's h264_mf encoder for
 *   background clip/highlight recording (and software recording fallback).
 *   When h264_mf fails on the first frame, TikTok shows an "Encoder problem /
 *   Codec not available" error modal and stops the live stream.
 *
 *   This DLL implements standard Windows IMFTransform + ICodecAPI for
 *   CLSID_MSH264EncoderMFT using statically linked Cisco OpenH264, providing
 *   real Annex-B H.264 encoding for NV12 and I420/IYUV video frames on any GPU
 *   or CPU under Wine/Proton.
 *
 * License: MIT (links statically against Cisco OpenH264, BSD-2-Clause)
 */

#define WIN32_LEAN_AND_MEAN
#define COBJMACROS
#include <windows.h>
#include <objbase.h>
#include <unknwn.h>
#include <mfapi.h>
#include <mfidl.h>
#include <mfobjects.h>
#include <mftransform.h>
#include <mferror.h>
#include <strmif.h>
#include <codecapi.h>

#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

#include "codec_api.h"
#include "codec_def.h"
#include "codec_app_def.h"

/* CLSID_MSH264EncoderMFT = {6CA50344-051A-4DED-9779-A43305165E35} */
static const GUID kCLSID_MSH264EncoderMFT = {
    0x6ca50344, 0x051a, 0x4ded,
    { 0x97, 0x79, 0xa4, 0x33, 0x05, 0x16, 0x5e, 0x35 }
};

/* IID_ICodecAPI = {901DB4C7-31CE-41A2-85DC-8FA0BF41B8DA} */
static const GUID kIID_ICodecAPI = {
    0x901db4c7, 0x31ce, 0x41a2,
    { 0x85, 0xdc, 0x8f, 0xa0, 0xbf, 0x41, 0xb8, 0xda }
};

/* Standard CodecAPI parameter GUIDs */
static const GUID kCODECAPI_AVEncCommonRateControlMode = {
    0x1c0608e9, 0x370c, 0x4710, { 0x8a, 0x58, 0xcb, 0x61, 0x81, 0xc4, 0x24, 0x23 }
};
static const GUID kCODECAPI_AVEncCommonMeanBitRate = {
    0xf7222374, 0x2144, 0x4815, { 0xb5, 0x50, 0xa3, 0x7f, 0x8e, 0x12, 0xee, 0x52 }
};
static const GUID kCODECAPI_AVEncCommonMaxBitRate = {
    0x9651eae4, 0x39b9, 0x4ebf, { 0x85, 0xef, 0xd7, 0xf4, 0x44, 0xec, 0x74, 0x65 }
};
static const GUID kCODECAPI_AVEncCommonQuality = {
    0xfcbf57a3, 0x7ea5, 0x4b0c, { 0x96, 0x44, 0x69, 0xb4, 0x0c, 0x39, 0xc3, 0x91 }
};
static const GUID kCODECAPI_AVEncCommonQualityVsSpeed = {
    0x98332df8, 0x03cd, 0x476b, { 0x89, 0xfa, 0x3f, 0x9e, 0x44, 0x2d, 0xec, 0x9f }
};
static const GUID kCODECAPI_AVEncCommonLowLatency = {
    0x9d3ecd55, 0x89e8, 0x490a, { 0x97, 0x0a, 0x0c, 0x95, 0x48, 0xd5, 0xa5, 0x6e }
};
static const GUID kCODECAPI_AVEncMPVGOPSize = {
    0x95f31b26, 0x95a4, 0x41aa, { 0x93, 0x03, 0x24, 0x6a, 0x7f, 0xc6, 0xee, 0xf1 }
};
static const GUID kCODECAPI_AVEncVideoForceKeyFrame = {
    0x398c1b98, 0x8353, 0x475a, { 0x9e, 0xf2, 0x8f, 0x26, 0x5d, 0x26, 0x03, 0x45 }
};
static const GUID kCODECAPI_AVEncH264CABACEnable = {
    0xee6cad62, 0xd305, 0x4248, { 0xa5, 0x0e, 0xe1, 0xb2, 0x55, 0xf7, 0xca, 0xf8 }
};
static const GUID kCODECAPI_AVEncMPVDefaultBPictureCount = {
    0x8d390aac, 0xdc5c, 0x4200, { 0xb5, 0x7f, 0x81, 0x4d, 0x04, 0xba, 0xba, 0xb2 }
};

/* MF_MT_MPEG_SEQUENCE_HEADER = {AB122231-9242-4663-91EF-DA841B8064B8} */
static const GUID kMF_MT_MPEG_SEQUENCE_HEADER = {
    0xab122231, 0x9242, 0x4663, { 0x91, 0xef, 0xda, 0x84, 0x1b, 0x80, 0x64, 0xb8 }
};

/* MFSampleExtension_CleanPoint = {9CDF01D8-A0F0-43BA-B077-EAA06CBD728A} */
static const GUID kMFSampleExtension_CleanPoint = {
    0x9cdf01d8, 0xa0f0, 0x43ba, { 0xb0, 0x77, 0xea, 0xa0, 0x6c, 0xbd, 0x72, 0x8a }
};

/* MF_TRANSFORM_ASYNC = {F81A699A-649A-497D-8C73-29F8FED6AD7A} */
static const GUID kMF_TRANSFORM_ASYNC = {
    0xf81a699a, 0x649a, 0x497d, { 0x8c, 0x73, 0x29, 0xf8, 0xfe, 0xd6, 0xad, 0x7a }
};

static LONG g_dll_refs = 0;

/* Structural validation marker checked by ttls_ubuntu.mfh264_fix */
__attribute__((used))
static const char kMFH264Marker[] = "TTLS_MFH264ENC_OPENH264_V1";

static inline bool guid_eq(const GUID &a, const GUID &b) {
    return memcmp(&a, &b, sizeof(GUID)) == 0;
}

static inline bool is_supported_input_subtype(const GUID &sub) {
    return guid_eq(sub, MFVideoFormat_NV12) ||
           guid_eq(sub, MFVideoFormat_I420) ||
           guid_eq(sub, MFVideoFormat_IYUV);
}

static inline uint32_t align_even(uint32_t v) {
    return (v >= 2) ? (v & ~1u) : 2u;
}

struct EncodedPacket {
    std::vector<uint8_t> data;
    LONGLONG sample_time;
    LONGLONG sample_duration;
    bool has_time;
    bool has_duration;
    bool is_keyframe;
};

class H264EncoderMFT final : public IMFTransform, public ICodecAPI {
public:
    H264EncoderMFT() : ref_count_(1) {
        InterlockedIncrement(&g_dll_refs);
        InitializeCriticalSection(&cs_);
        MFCreateAttributes(&attributes_, 4);
        if (attributes_) {
            attributes_->SetUINT32(kMF_TRANSFORM_ASYNC, 0);
        }
    }

    ~H264EncoderMFT() {
        DestroyEncoderLocked();
        if (input_type_) input_type_->Release();
        if (output_type_) output_type_->Release();
        if (attributes_) attributes_->Release();
        DeleteCriticalSection(&cs_);
        InterlockedDecrement(&g_dll_refs);
    }

    /* IUnknown */
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (guid_eq(riid, IID_IUnknown) || guid_eq(riid, IID_IMFTransform)) {
            *ppv = static_cast<IMFTransform *>(this);
            AddRef();
            return S_OK;
        }
        if (guid_eq(riid, kIID_ICodecAPI)) {
            *ppv = static_cast<ICodecAPI *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override {
        return (ULONG)InterlockedIncrement(&ref_count_);
    }

    ULONG STDMETHODCALLTYPE Release() override {
        ULONG r = (ULONG)InterlockedDecrement(&ref_count_);
        if (r == 0) {
            delete this;
        }
        return r;
    }

    /* IMFTransform */
    HRESULT STDMETHODCALLTYPE GetStreamLimits(
        DWORD *pdwInputMinimum, DWORD *pdwInputMaximum,
        DWORD *pdwOutputMinimum, DWORD *pdwOutputMaximum) override
    {
        if (!pdwInputMinimum || !pdwInputMaximum || !pdwOutputMinimum || !pdwOutputMaximum)
            return E_POINTER;
        *pdwInputMinimum = 1;
        *pdwInputMaximum = 1;
        *pdwOutputMinimum = 1;
        *pdwOutputMaximum = 1;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetStreamCount(DWORD *pcInputStreams, DWORD *pcOutputStreams) override {
        if (!pcInputStreams || !pcOutputStreams) return E_POINTER;
        *pcInputStreams = 1;
        *pcOutputStreams = 1;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetStreamIDs(
        DWORD dwInputIDArraySize, DWORD *pdwInputIDs,
        DWORD dwOutputIDArraySize, DWORD *pdwOutputIDs) override
    {
        (void)dwInputIDArraySize;
        (void)pdwInputIDs;
        (void)dwOutputIDArraySize;
        (void)pdwOutputIDs;
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetInputStreamInfo(DWORD dwInputStreamID, MFT_INPUT_STREAM_INFO *pStreamInfo) override {
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!pStreamInfo) return E_POINTER;
        EnterCriticalSection(&cs_);
        uint32_t w = width_ ? width_ : 640;
        uint32_t h = height_ ? height_ : 480;
        LeaveCriticalSection(&cs_);
        pStreamInfo->hnsMaxLatency = 0;
        pStreamInfo->dwFlags = MFT_INPUT_STREAM_WHOLE_SAMPLES | MFT_INPUT_STREAM_SINGLE_SAMPLE_PER_BUFFER;
        pStreamInfo->cbSize = w * h * 3 / 2;
        pStreamInfo->cbMaxLookahead = 0;
        pStreamInfo->cbAlignment = 0;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetOutputStreamInfo(DWORD dwOutputStreamID, MFT_OUTPUT_STREAM_INFO *pStreamInfo) override {
        if (dwOutputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!pStreamInfo) return E_POINTER;
        EnterCriticalSection(&cs_);
        uint32_t w = width_ ? width_ : 1280;
        uint32_t h = height_ ? height_ : 720;
        LeaveCriticalSection(&cs_);
        uint32_t sz = w * h * 2;
        if (sz < 1024 * 1024) sz = 1024 * 1024;
        pStreamInfo->dwFlags = MFT_OUTPUT_STREAM_WHOLE_SAMPLES | MFT_OUTPUT_STREAM_SINGLE_SAMPLE_PER_BUFFER;
        pStreamInfo->cbSize = sz;
        pStreamInfo->cbAlignment = 16;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetAttributes(IMFAttributes **pAttributes) override {
        if (!pAttributes) return E_POINTER;
        EnterCriticalSection(&cs_);
        *pAttributes = attributes_;
        if (*pAttributes) (*pAttributes)->AddRef();
        LeaveCriticalSection(&cs_);
        return (*pAttributes) ? S_OK : E_OUTOFMEMORY;
    }

    HRESULT STDMETHODCALLTYPE GetInputStreamAttributes(DWORD, IMFAttributes **) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetOutputStreamAttributes(DWORD, IMFAttributes **) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE DeleteInputStream(DWORD) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE AddInputStreams(DWORD, DWORD *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetInputAvailableType(DWORD dwInputStreamID, DWORD dwTypeIndex, IMFMediaType **ppType) override {
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!ppType) return E_POINTER;
        static const GUID kSubtypes[] = {
            MFVideoFormat_NV12,
            MFVideoFormat_I420,
            MFVideoFormat_IYUV
        };
        if (dwTypeIndex >= 3) return MF_E_NO_MORE_TYPES;

        IMFMediaType *mt = nullptr;
        HRESULT hr = MFCreateMediaType(&mt);
        if (FAILED(hr)) return hr;
        mt->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
        mt->SetGUID(MF_MT_SUBTYPE, kSubtypes[dwTypeIndex]);
        EnterCriticalSection(&cs_);
        if (width_ && height_) {
            MFSetAttributeSize(mt, MF_MT_FRAME_SIZE, width_, height_);
        }
        if (fps_num_ && fps_den_) {
            MFSetAttributeRatio(mt, MF_MT_FRAME_RATE, fps_num_, fps_den_);
        }
        LeaveCriticalSection(&cs_);
        *ppType = mt;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetOutputAvailableType(DWORD dwOutputStreamID, DWORD dwTypeIndex, IMFMediaType **ppType) override {
        if (dwOutputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!ppType) return E_POINTER;
        if (dwTypeIndex > 0) return MF_E_NO_MORE_TYPES;

        IMFMediaType *mt = nullptr;
        HRESULT hr = MFCreateMediaType(&mt);
        if (FAILED(hr)) return hr;
        mt->SetGUID(MF_MT_MAJOR_TYPE, MFMediaType_Video);
        mt->SetGUID(MF_MT_SUBTYPE, MFVideoFormat_H264);
        EnterCriticalSection(&cs_);
        if (width_ && height_) {
            MFSetAttributeSize(mt, MF_MT_FRAME_SIZE, width_, height_);
        }
        if (fps_num_ && fps_den_) {
            MFSetAttributeRatio(mt, MF_MT_FRAME_RATE, fps_num_, fps_den_);
        }
        LeaveCriticalSection(&cs_);
        *ppType = mt;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE SetInputType(DWORD dwInputStreamID, IMFMediaType *pType, DWORD dwFlags) override {
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;

        EnterCriticalSection(&cs_);
        if (!pType) {
            if (!(dwFlags & MFT_SET_TYPE_TEST_ONLY)) {
                if (input_type_) { input_type_->Release(); input_type_ = nullptr; }
                DestroyEncoderLocked();
            }
            LeaveCriticalSection(&cs_);
            return S_OK;
        }

        GUID major = {}, sub = {};
        if (FAILED(pType->GetGUID(MF_MT_MAJOR_TYPE, &major)) || !guid_eq(major, MFMediaType_Video) ||
            FAILED(pType->GetGUID(MF_MT_SUBTYPE, &sub)) || !is_supported_input_subtype(sub))
        {
            LeaveCriticalSection(&cs_);
            return MF_E_INVALIDMEDIATYPE;
        }

        UINT32 w = 0, h = 0;
        if (SUCCEEDED(MFGetAttributeSize(pType, MF_MT_FRAME_SIZE, &w, &h))) {
            if (w == 0 || h == 0 || w > 8192 || h > 8192) {
                LeaveCriticalSection(&cs_);
                return MF_E_INVALIDMEDIATYPE;
            }
        }

        if (dwFlags & MFT_SET_TYPE_TEST_ONLY) {
            LeaveCriticalSection(&cs_);
            return S_OK;
        }

        IMFMediaType *cloned = nullptr;
        HRESULT hr = MFCreateMediaType(&cloned);
        if (SUCCEEDED(hr)) {
            hr = pType->CopyAllItems(cloned);
        }
        if (FAILED(hr)) {
            if (cloned) cloned->Release();
            LeaveCriticalSection(&cs_);
            return hr;
        }

        if (input_type_) input_type_->Release();
        input_type_ = cloned;
        input_subtype_ = sub;
        if (w && h) {
            width_ = w;
            height_ = h;
        }

        UINT32 fn = 0, fd = 0;
        if (SUCCEEDED(MFGetAttributeRatio(pType, MF_MT_FRAME_RATE, &fn, &fd)) && fn && fd) {
            fps_num_ = fn;
            fps_den_ = fd;
        }

        UINT32 stride_u32 = 0;
        if (SUCCEEDED(pType->GetUINT32(MF_MT_DEFAULT_STRIDE, &stride_u32)) && stride_u32 != 0) {
            input_stride_ = (int32_t)stride_u32;
        } else {
            input_stride_ = (int32_t)width_;
        }

        if (output_type_ && width_ && height_) {
            EnsureEncoderLocked(true);
        }
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE SetOutputType(DWORD dwOutputStreamID, IMFMediaType *pType, DWORD dwFlags) override {
        if (dwOutputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;

        EnterCriticalSection(&cs_);
        if (!pType) {
            if (!(dwFlags & MFT_SET_TYPE_TEST_ONLY)) {
                if (output_type_) { output_type_->Release(); output_type_ = nullptr; }
                DestroyEncoderLocked();
            }
            LeaveCriticalSection(&cs_);
            return S_OK;
        }

        GUID major = {}, sub = {};
        if (FAILED(pType->GetGUID(MF_MT_MAJOR_TYPE, &major)) || !guid_eq(major, MFMediaType_Video) ||
            FAILED(pType->GetGUID(MF_MT_SUBTYPE, &sub)) || !guid_eq(sub, MFVideoFormat_H264))
        {
            LeaveCriticalSection(&cs_);
            return MF_E_INVALIDMEDIATYPE;
        }

        UINT32 w = 0, h = 0;
        if (SUCCEEDED(MFGetAttributeSize(pType, MF_MT_FRAME_SIZE, &w, &h))) {
            if (w == 0 || h == 0 || w > 8192 || h > 8192) {
                LeaveCriticalSection(&cs_);
                return MF_E_INVALIDMEDIATYPE;
            }
        }

        if (dwFlags & MFT_SET_TYPE_TEST_ONLY) {
            LeaveCriticalSection(&cs_);
            return S_OK;
        }

        IMFMediaType *cloned = nullptr;
        HRESULT hr = MFCreateMediaType(&cloned);
        if (SUCCEEDED(hr)) {
            hr = pType->CopyAllItems(cloned);
        }
        if (FAILED(hr)) {
            if (cloned) cloned->Release();
            LeaveCriticalSection(&cs_);
            return hr;
        }

        if (output_type_) output_type_->Release();
        output_type_ = cloned;
        if (w && h) {
            width_ = w;
            height_ = h;
        }

        UINT32 fn = 0, fd = 0;
        if (SUCCEEDED(MFGetAttributeRatio(pType, MF_MT_FRAME_RATE, &fn, &fd)) && fn && fd) {
            fps_num_ = fn;
            fps_den_ = fd;
        }

        UINT32 br = 0;
        if (SUCCEEDED(pType->GetUINT32(MF_MT_AVG_BITRATE, &br)) && br > 0) {
            bitrate_ = br;
        }

        if (input_type_ && width_ && height_) {
            EnsureEncoderLocked(true);
        }
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetInputCurrentType(DWORD dwInputStreamID, IMFMediaType **ppType) override {
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!ppType) return E_POINTER;
        EnterCriticalSection(&cs_);
        if (!input_type_) {
            LeaveCriticalSection(&cs_);
            return MF_E_TRANSFORM_TYPE_NOT_SET;
        }
        IMFMediaType *cloned = nullptr;
        HRESULT hr = MFCreateMediaType(&cloned);
        if (SUCCEEDED(hr)) hr = input_type_->CopyAllItems(cloned);
        LeaveCriticalSection(&cs_);
        if (FAILED(hr)) {
            if (cloned) cloned->Release();
            return hr;
        }
        *ppType = cloned;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetOutputCurrentType(DWORD dwOutputStreamID, IMFMediaType **ppType) override {
        if (dwOutputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!ppType) return E_POINTER;
        EnterCriticalSection(&cs_);
        if (!output_type_) {
            LeaveCriticalSection(&cs_);
            return MF_E_TRANSFORM_TYPE_NOT_SET;
        }
        if (input_type_ && width_ && height_ && !encoder_) {
            EnsureEncoderLocked(false);
        }
        IMFMediaType *cloned = nullptr;
        HRESULT hr = MFCreateMediaType(&cloned);
        if (SUCCEEDED(hr)) hr = output_type_->CopyAllItems(cloned);
        LeaveCriticalSection(&cs_);
        if (FAILED(hr)) {
            if (cloned) cloned->Release();
            return hr;
        }
        *ppType = cloned;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetInputStatus(DWORD dwInputStreamID, DWORD *pdwFlags) override {
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!pdwFlags) return E_POINTER;
        EnterCriticalSection(&cs_);
        *pdwFlags = pending_.empty() ? MFT_INPUT_STATUS_ACCEPT_DATA : 0;
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetOutputStatus(DWORD *pdwFlags) override {
        if (!pdwFlags) return E_POINTER;
        EnterCriticalSection(&cs_);
        *pdwFlags = pending_.empty() ? 0 : MFT_OUTPUT_STATUS_SAMPLE_READY;
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE SetOutputBounds(LONGLONG, LONGLONG) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE ProcessEvent(DWORD, IMFMediaEvent *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE ProcessMessage(MFT_MESSAGE_TYPE eMessage, ULONG_PTR ulParam) override {
        (void)ulParam;
        EnterCriticalSection(&cs_);
        switch (eMessage) {
            case MFT_MESSAGE_COMMAND_FLUSH:
                pending_.clear();
                draining_ = false;
                if (encoder_) {
                    encoder_->ForceIntraFrame(true);
                }
                break;
            case MFT_MESSAGE_COMMAND_DRAIN:
                draining_ = true;
                break;
            case MFT_MESSAGE_NOTIFY_BEGIN_STREAMING:
            case MFT_MESSAGE_NOTIFY_START_OF_STREAM:
                draining_ = false;
                if (input_type_ && output_type_ && width_ && height_) {
                    EnsureEncoderLocked(false);
                }
                break;
            case MFT_MESSAGE_NOTIFY_END_OF_STREAM:
            case MFT_MESSAGE_NOTIFY_END_STREAMING:
                break;
            default:
                break;
        }
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE ProcessInput(DWORD dwInputStreamID, IMFSample *pSample, DWORD dwFlags) override {
        (void)dwFlags;
        if (dwInputStreamID != 0) return MF_E_INVALIDSTREAMNUMBER;
        if (!pSample) return E_POINTER;

        EnterCriticalSection(&cs_);
        if (!input_type_ || !output_type_ || !width_ || !height_) {
            LeaveCriticalSection(&cs_);
            return MF_E_TRANSFORM_TYPE_NOT_SET;
        }
        if (!pending_.empty()) {
            LeaveCriticalSection(&cs_);
            return MF_E_NOTACCEPTING;
        }
        HRESULT init_hr = EnsureEncoderLocked(false);
        if (FAILED(init_hr)) {
            LeaveCriticalSection(&cs_);
            return init_hr;
        }

        IMFMediaBuffer *buf = nullptr;
        HRESULT hr = pSample->ConvertToContiguousBuffer(&buf);
        if (FAILED(hr) || !buf) {
            LeaveCriticalSection(&cs_);
            return FAILED(hr) ? hr : E_FAIL;
        }

        BYTE *raw = nullptr;
        DWORD max_len = 0, cur_len = 0;
        hr = buf->Lock(&raw, &max_len, &cur_len);
        if (FAILED(hr) || !raw) {
            buf->Release();
            LeaveCriticalSection(&cs_);
            return FAILED(hr) ? hr : E_FAIL;
        }

        uint32_t enc_w = enc_width_;
        uint32_t enc_h = enc_height_;
        uint32_t src_stride = (input_stride_ > 0) ? (uint32_t)input_stride_ : width_;
        if (src_stride < enc_w) src_stride = enc_w;

        size_t y_plane_bytes = (size_t)src_stride * height_;
        size_t min_needed = (size_t)enc_w * enc_h * 3 / 2;
        if (cur_len < min_needed) {
            buf->Unlock();
            buf->Release();
            LeaveCriticalSection(&cs_);
            return MF_E_INVALIDMEDIATYPE;
        }

        SSourcePicture pic;
        memset(&pic, 0, sizeof(pic));
        pic.iPicWidth = (int)enc_w;
        pic.iPicHeight = (int)enc_h;
        pic.iColorFormat = videoFormatI420;

        LONGLONG pts = 0, dur = 0;
        bool has_pts = SUCCEEDED(pSample->GetSampleTime(&pts));
        bool has_dur = SUCCEEDED(pSample->GetSampleDuration(&dur));
        pic.uiTimeStamp = has_pts ? (pts / 10000LL) : (LONGLONG)(frame_index_ * 1000LL * fps_den_ / (fps_num_ ? fps_num_ : 30));

        if (guid_eq(input_subtype_, MFVideoFormat_NV12)) {
            uint32_t half_w = enc_w / 2;
            uint32_t half_h = enc_h / 2;
            if (u_buf_.size() < (size_t)half_w * half_h) {
                u_buf_.resize((size_t)half_w * half_h);
                v_buf_.resize((size_t)half_w * half_h);
            }
            const uint8_t *uv_src = raw + y_plane_bytes;
            if (y_plane_bytes + (size_t)src_stride * half_h > cur_len) {
                /* Tightly packed fallback if stride differed from height */
                uv_src = raw + (size_t)enc_w * enc_h;
                src_stride = enc_w;
            }
            for (uint32_t row = 0; row < half_h; ++row) {
                const uint8_t *s = uv_src + (size_t)row * src_stride;
                uint8_t *du = u_buf_.data() + (size_t)row * half_w;
                uint8_t *dv = v_buf_.data() + (size_t)row * half_w;
                for (uint32_t col = 0; col < half_w; ++col) {
                    du[col] = s[col * 2];
                    dv[col] = s[col * 2 + 1];
                }
            }
            pic.iStride[0] = (int)src_stride;
            pic.iStride[1] = (int)half_w;
            pic.iStride[2] = (int)half_w;
            pic.pData[0] = raw;
            pic.pData[1] = u_buf_.data();
            pic.pData[2] = v_buf_.data();
        } else {
            /* I420 / IYUV */
            uint32_t half_stride = src_stride / 2;
            uint32_t half_h = height_ / 2;
            size_t u_off = y_plane_bytes;
            size_t v_off = y_plane_bytes + (size_t)half_stride * half_h;
            if (v_off + (size_t)half_stride * (enc_h / 2) > cur_len) {
                src_stride = enc_w;
                half_stride = enc_w / 2;
                u_off = (size_t)enc_w * enc_h;
                v_off = u_off + (size_t)half_stride * (enc_h / 2);
            }
            pic.iStride[0] = (int)src_stride;
            pic.iStride[1] = (int)half_stride;
            pic.iStride[2] = (int)half_stride;
            pic.pData[0] = raw;
            pic.pData[1] = raw + u_off;
            pic.pData[2] = raw + v_off;
        }

        if (force_keyframe_) {
            encoder_->ForceIntraFrame(true);
            force_keyframe_ = false;
        }

        SFrameBSInfo info;
        memset(&info, 0, sizeof(info));
        int enc_ret = encoder_->EncodeFrame(&pic, &info);
        buf->Unlock();
        buf->Release();

        if (enc_ret != cmResultSuccess) {
            LeaveCriticalSection(&cs_);
            return E_FAIL;
        }

        ++frame_index_;

        if (info.eFrameType != videoFrameTypeSkip && info.iFrameSizeInBytes > 0) {
            EncodedPacket pkt;
            pkt.sample_time = pts;
            pkt.sample_duration = dur;
            pkt.has_time = has_pts;
            pkt.has_duration = has_dur;
            pkt.is_keyframe = (info.eFrameType == videoFrameTypeIDR || info.eFrameType == videoFrameTypeI);
            pkt.data.reserve((size_t)info.iFrameSizeInBytes);

            for (int l = 0; l < info.iLayerNum; ++l) {
                const SLayerBSInfo &layer = info.sLayerInfo[l];
                size_t layer_bytes = 0;
                for (int n = 0; n < layer.iNalCount; ++n) {
                    layer_bytes += (size_t)layer.pNalLengthInByte[n];
                }
                if (layer_bytes > 0 && layer.pBsBuf) {
                    pkt.data.insert(pkt.data.end(), layer.pBsBuf, layer.pBsBuf + layer_bytes);
                }
            }

            if (!pkt.data.empty()) {
                pending_.push_back(std::move(pkt));
            }
        }

        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE ProcessOutput(
        DWORD dwFlags, DWORD cOutputBufferCount,
        MFT_OUTPUT_DATA_BUFFER *pOutputSamples, DWORD *pdwStatus) override
    {
        (void)dwFlags;
        if (!pOutputSamples || !pdwStatus) return E_POINTER;
        *pdwStatus = 0;
        if (cOutputBufferCount < 1) return E_INVALIDARG;

        EnterCriticalSection(&cs_);
        if (!input_type_ || !output_type_) {
            LeaveCriticalSection(&cs_);
            return MF_E_TRANSFORM_TYPE_NOT_SET;
        }
        if (pending_.empty()) {
            LeaveCriticalSection(&cs_);
            return MF_E_TRANSFORM_NEED_MORE_INPUT;
        }

        EncodedPacket pkt = std::move(pending_.front());
        pending_.erase(pending_.begin());
        LeaveCriticalSection(&cs_);

        IMFSample *sample = pOutputSamples[0].pSample;
        if (!sample) {
            return E_INVALIDARG;
        }

        IMFMediaBuffer *out_buf = nullptr;
        HRESULT hr = sample->GetBufferByIndex(0, &out_buf);
        if (FAILED(hr) || !out_buf) {
            return FAILED(hr) ? hr : E_FAIL;
        }

        BYTE *dst = nullptr;
        DWORD max_len = 0, cur_len = 0;
        hr = out_buf->Lock(&dst, &max_len, &cur_len);
        if (FAILED(hr) || !dst) {
            out_buf->Release();
            return FAILED(hr) ? hr : E_FAIL;
        }

        if (max_len < pkt.data.size()) {
            out_buf->Unlock();
            out_buf->Release();
            return MF_E_BUFFERTOOSMALL;
        }

        memcpy(dst, pkt.data.data(), pkt.data.size());
        out_buf->Unlock();
        out_buf->SetCurrentLength((DWORD)pkt.data.size());
        out_buf->Release();

        if (pkt.has_time) {
            sample->SetSampleTime(pkt.sample_time);
        }
        if (pkt.has_duration) {
            sample->SetSampleDuration(pkt.sample_duration);
        }
        sample->SetUINT32(kMFSampleExtension_CleanPoint, pkt.is_keyframe ? 1u : 0u);
        pOutputSamples[0].dwStatus = 0;
        pOutputSamples[0].pEvents = nullptr;
        return S_OK;
    }

    /* ICodecAPI */
    HRESULT STDMETHODCALLTYPE IsSupported(const GUID *Api) override {
        if (!Api) return E_POINTER;
        if (guid_eq(*Api, kCODECAPI_AVEncCommonMeanBitRate) ||
            guid_eq(*Api, kCODECAPI_AVEncCommonMaxBitRate) ||
            guid_eq(*Api, kCODECAPI_AVEncCommonRateControlMode) ||
            guid_eq(*Api, kCODECAPI_AVEncCommonQuality) ||
            guid_eq(*Api, kCODECAPI_AVEncCommonQualityVsSpeed) ||
            guid_eq(*Api, kCODECAPI_AVEncCommonLowLatency) ||
            guid_eq(*Api, kCODECAPI_AVEncMPVGOPSize) ||
            guid_eq(*Api, kCODECAPI_AVEncVideoForceKeyFrame) ||
            guid_eq(*Api, kCODECAPI_AVEncH264CABACEnable) ||
            guid_eq(*Api, kCODECAPI_AVEncMPVDefaultBPictureCount))
        {
            return S_OK;
        }
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE IsModifiable(const GUID *Api) override {
        return IsSupported(Api);
    }

    HRESULT STDMETHODCALLTYPE GetParameterRange(const GUID *, VARIANT *, VARIANT *, VARIANT *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetParameterValues(const GUID *, VARIANT **, ULONG *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetDefaultValue(const GUID *, VARIANT *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE GetValue(const GUID *Api, VARIANT *Value) override {
        if (!Api || !Value) return E_POINTER;
        VariantInit(Value);
        EnterCriticalSection(&cs_);
        if (guid_eq(*Api, kCODECAPI_AVEncCommonMeanBitRate)) {
            Value->vt = VT_UI4;
            Value->ulVal = bitrate_;
            LeaveCriticalSection(&cs_);
            return S_OK;
        }
        if (guid_eq(*Api, kCODECAPI_AVEncMPVGOPSize)) {
            Value->vt = VT_UI4;
            Value->ulVal = gop_size_;
            LeaveCriticalSection(&cs_);
            return S_OK;
        }
        LeaveCriticalSection(&cs_);
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE SetValue(const GUID *Api, VARIANT *Value) override {
        if (!Api || !Value) return E_POINTER;
        EnterCriticalSection(&cs_);
        uint32_t uval = 0;
        if (Value->vt == VT_UI4) uval = Value->ulVal;
        else if (Value->vt == VT_I4) uval = (uint32_t)Value->lVal;
        else if (Value->vt == VT_BOOL) uval = Value->boolVal ? 1u : 0u;

        if (guid_eq(*Api, kCODECAPI_AVEncCommonMeanBitRate) && uval > 0) {
            bitrate_ = uval;
            if (encoder_) {
                SBitrateInfo bi;
                bi.iLayer = SPATIAL_LAYER_ALL;
                bi.iBitrate = (int)bitrate_;
                encoder_->SetOption(ENCODER_OPTION_BITRATE, &bi);
            }
        } else if (guid_eq(*Api, kCODECAPI_AVEncCommonMaxBitRate) && uval > 0) {
            max_bitrate_ = uval;
        } else if (guid_eq(*Api, kCODECAPI_AVEncMPVGOPSize) && uval > 0) {
            gop_size_ = uval;
        } else if (guid_eq(*Api, kCODECAPI_AVEncVideoForceKeyFrame) && uval > 0) {
            force_keyframe_ = true;
            if (encoder_) {
                encoder_->ForceIntraFrame(true);
            }
        }
        LeaveCriticalSection(&cs_);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE RegisterForEvent(const GUID *, LONG_PTR) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE UnregisterForEvent(const GUID *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE SetAllDefaults() override {
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE SetValueWithNotify(const GUID *Api, VARIANT *Value, GUID **ChangedParam, ULONG *ChangedParamCount) override {
        if (ChangedParam) *ChangedParam = nullptr;
        if (ChangedParamCount) *ChangedParamCount = 0;
        return SetValue(Api, Value);
    }

    HRESULT STDMETHODCALLTYPE SetAllDefaultsWithNotify(GUID **ChangedParam, ULONG *ChangedParamCount) override {
        if (ChangedParam) *ChangedParam = nullptr;
        if (ChangedParamCount) *ChangedParamCount = 0;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE GetAllSettings(IStream *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE SetAllSettings(IStream *) override {
        return E_NOTIMPL;
    }

    HRESULT STDMETHODCALLTYPE SetAllSettingsWithNotify(IStream *, GUID **ChangedParam, ULONG *ChangedParamCount) override {
        if (ChangedParam) *ChangedParam = nullptr;
        if (ChangedParamCount) *ChangedParamCount = 0;
        return E_NOTIMPL;
    }

private:
    void DestroyEncoderLocked() {
        if (encoder_) {
            encoder_->Uninitialize();
            WelsDestroySVCEncoder(encoder_);
            encoder_ = nullptr;
        }
        pending_.clear();
        enc_width_ = 0;
        enc_height_ = 0;
        frame_index_ = 0;
    }

    HRESULT EnsureEncoderLocked(bool reconfigure) {
        uint32_t ew = align_even(width_);
        uint32_t eh = align_even(height_);
        if (encoder_ && !reconfigure && enc_width_ == ew && enc_height_ == eh) {
            return S_OK;
        }
        DestroyEncoderLocked();

        if (WelsCreateSVCEncoder(&encoder_) != 0 || !encoder_) {
            encoder_ = nullptr;
            return E_FAIL;
        }

        int log_level = WELS_LOG_QUIET;
        encoder_->SetOption(ENCODER_OPTION_TRACE_LEVEL, &log_level);

        SEncParamExt param;
        memset(&param, 0, sizeof(param));
        encoder_->GetDefaultParams(&param);

        float fps = (fps_num_ > 0 && fps_den_ > 0) ? ((float)fps_num_ / (float)fps_den_) : 30.0f;
        if (fps < 1.0f) fps = 1.0f;
        if (fps > 120.0f) fps = 120.0f;

        uint32_t target_br = bitrate_ ? bitrate_ : 1500000u;
        uint32_t max_br = max_bitrate_ > target_br ? max_bitrate_ : (target_br * 2u);

        param.iUsageType = CAMERA_VIDEO_REAL_TIME;
        param.iPicWidth = (int)ew;
        param.iPicHeight = (int)eh;
        param.iTargetBitrate = (int)target_br;
        param.iMaxBitrate = (int)max_br;
        param.iRCMode = RC_BITRATE_MODE;
        param.fMaxFrameRate = fps;
        param.iTemporalLayerNum = 1;
        param.iSpatialLayerNum = 1;
        param.iMultipleThreadIdc = 0;
        param.uiIntraPeriod = gop_size_ ? gop_size_ : (uint32_t)(fps * 2.0f);
        param.eSpsPpsIdStrategy = CONSTANT_ID;
        param.bEnableFrameSkip = false;
        param.bPrefixNalAddingCtrl = false;
        param.iEntropyCodingModeFlag = 0; /* CAVLC for maximum compatibility */
        param.iComplexityMode = LOW_COMPLEXITY;
        param.bEnableDenoise = false;
        param.bEnableBackgroundDetection = true;
        param.bEnableAdaptiveQuant = false;
        param.bEnableSceneChangeDetect = true;

        param.sSpatialLayers[0].iVideoWidth = (int)ew;
        param.sSpatialLayers[0].iVideoHeight = (int)eh;
        param.sSpatialLayers[0].fFrameRate = fps;
        param.sSpatialLayers[0].iSpatialBitrate = (int)target_br;
        param.sSpatialLayers[0].iMaxSpatialBitrate = (int)max_br;
        param.sSpatialLayers[0].sSliceArgument.uiSliceMode = SM_SINGLE_SLICE;

        if (encoder_->InitializeExt(&param) != cmResultSuccess) {
            DestroyEncoderLocked();
            return E_FAIL;
        }

        int fmt = videoFormatI420;
        encoder_->SetOption(ENCODER_OPTION_DATAFORMAT, &fmt);

        enc_width_ = ew;
        enc_height_ = eh;
        frame_index_ = 0;

        /* Populate MF_MT_MPEG_SEQUENCE_HEADER (SPS+PPS) on output_type_ for MP4 muxers */
        if (output_type_) {
            SFrameBSInfo ps_info;
            memset(&ps_info, 0, sizeof(ps_info));
            if (encoder_->EncodeParameterSets(&ps_info) == cmResultSuccess) {
                std::vector<uint8_t> hdr;
                for (int l = 0; l < ps_info.iLayerNum; ++l) {
                    const SLayerBSInfo &layer = ps_info.sLayerInfo[l];
                    size_t len = 0;
                    for (int n = 0; n < layer.iNalCount; ++n) {
                        len += (size_t)layer.pNalLengthInByte[n];
                    }
                    if (len > 0 && layer.pBsBuf) {
                        hdr.insert(hdr.end(), layer.pBsBuf, layer.pBsBuf + len);
                    }
                }
                if (!hdr.empty()) {
                    output_type_->SetBlob(kMF_MT_MPEG_SEQUENCE_HEADER, hdr.data(), (UINT32)hdr.size());
                }
            }
        }

        return S_OK;
    }

    LONG ref_count_;
    CRITICAL_SECTION cs_;
    IMFAttributes *attributes_ = nullptr;
    IMFMediaType *input_type_ = nullptr;
    IMFMediaType *output_type_ = nullptr;
    GUID input_subtype_ = MFVideoFormat_NV12;
    uint32_t width_ = 0;
    uint32_t height_ = 0;
    int32_t input_stride_ = 0;
    uint32_t fps_num_ = 30;
    uint32_t fps_den_ = 1;
    uint32_t bitrate_ = 1500000;
    uint32_t max_bitrate_ = 0;
    uint32_t gop_size_ = 60;
    bool force_keyframe_ = false;
    bool draining_ = false;
    uint32_t enc_width_ = 0;
    uint32_t enc_height_ = 0;
    uint64_t frame_index_ = 0;
    ISVCEncoder *encoder_ = nullptr;
    std::vector<uint8_t> u_buf_;
    std::vector<uint8_t> v_buf_;
    std::vector<EncodedPacket> pending_;
};

class H264EncoderClassFactory final : public IClassFactory {
public:
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID riid, void **ppv) override {
        if (!ppv) return E_POINTER;
        if (guid_eq(riid, IID_IUnknown) || guid_eq(riid, IID_IClassFactory)) {
            *ppv = static_cast<IClassFactory *>(this);
            AddRef();
            return S_OK;
        }
        *ppv = nullptr;
        return E_NOINTERFACE;
    }

    ULONG STDMETHODCALLTYPE AddRef() override {
        return (ULONG)InterlockedIncrement(&g_dll_refs);
    }

    ULONG STDMETHODCALLTYPE Release() override {
        return (ULONG)InterlockedDecrement(&g_dll_refs);
    }

    HRESULT STDMETHODCALLTYPE CreateInstance(IUnknown *pUnkOuter, REFIID riid, void **ppvObject) override {
        if (!ppvObject) return E_POINTER;
        *ppvObject = nullptr;
        if (pUnkOuter) return CLASS_E_NOAGGREGATION;

        H264EncoderMFT *mft = new H264EncoderMFT();
        if (!mft) return E_OUTOFMEMORY;
        HRESULT hr = mft->QueryInterface(riid, ppvObject);
        mft->Release();
        return hr;
    }

    HRESULT STDMETHODCALLTYPE LockServer(BOOL fLock) override {
        if (fLock) InterlockedIncrement(&g_dll_refs);
        else InterlockedDecrement(&g_dll_refs);
        return S_OK;
    }
};

static H264EncoderClassFactory g_class_factory;

extern "C" {

BOOL WINAPI DllMain(HINSTANCE hinst, DWORD reason, LPVOID reserved) {
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        DisableThreadLibraryCalls(hinst);
    }
    return TRUE;
}

HRESULT WINAPI DllCanUnloadNow(void) {
    return (g_dll_refs == 0) ? S_OK : S_FALSE;
}

HRESULT WINAPI DllGetClassObject(REFCLSID rclsid, REFIID riid, LPVOID *ppv) {
    if (!ppv) return E_POINTER;
    *ppv = nullptr;
    if (!guid_eq(rclsid, kCLSID_MSH264EncoderMFT)) {
        return CLASS_E_CLASSNOTAVAILABLE;
    }
    return g_class_factory.QueryInterface(riid, ppv);
}

HRESULT WINAPI DllRegisterServer(void) {
    return S_OK;
}

HRESULT WINAPI DllUnregisterServer(void) {
    return S_OK;
}

} /* extern "C" */
