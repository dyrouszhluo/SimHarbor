#include "edits.h"

#include <hilog/log.h>
#include <napi/native_api.h>
#include <memory>

namespace {
struct Work {
    cutleaf::Request request;
    std::optional<cutleaf::PreviewFrame> preview;
    std::vector<uint8_t> rgba;
    napi_deferred deferred = nullptr;
    napi_async_work handle = nullptr;
    std::string error;
};

void check(napi_status status)
{
    if (status != napi_ok) throw std::runtime_error("Invalid Cutleaf invocation");
}

std::string stringValue(napi_env env, napi_value value)
{
    size_t length;
    check(napi_get_value_string_utf8(env, value, nullptr, 0, &length));
    std::string text(length, '\0');
    check(napi_get_value_string_utf8(env, value, text.data(), length + 1, &length));
    return text;
}

void readRequest(napi_env env, napi_callback_info info, cutleaf::Request &req)
{
    napi_value args[11];
    size_t count = 11;
    check(napi_get_cb_info(env, info, &count, args, nullptr, nullptr));
    if (count != 11) throw std::invalid_argument("Missing export arguments");
    check(napi_get_value_int32(env, args[0], &req.fd));
    check(napi_get_value_int64(env, args[1], &req.offset));
    check(napi_get_value_int64(env, args[2], &req.length));
    req.output = stringValue(env, args[3]);
    uint32_t length;
    check(napi_get_array_length(env, args[4], &length));
    if (!length || length % 3) throw std::invalid_argument("Invalid timeline");
    auto number = [&](uint32_t i) {
        napi_value value;
        double result;
        check(napi_get_element(env, args[4], i, &value));
        check(napi_get_value_double(env, value, &result));
        return result;
    };
    for (uint32_t i = 0; i < length; i += 3) {
        req.timeline.append({number(i), number(i + 1), number(i + 2)});
    }
    req.crop = stringValue(env, args[5]);
    req.filter = stringValue(env, args[6]);
    check(napi_get_value_double(env, args[7], &req.brightness));
    check(napi_get_value_bool(env, args[8], &req.muted));
    check(napi_get_value_double(env, args[9], &req.contrast));
    check(napi_get_value_double(env, args[10], &req.saturation));
}

void readFrame(napi_env env, napi_callback_info info, Work &job)
{
    napi_value args[9];
    size_t count = 9;
    check(napi_get_cb_info(env, info, &count, args, nullptr, nullptr));
    if (count != 8) throw std::invalid_argument("Expected eight preview arguments");
    auto number = [&](int i) {
        double result;
        check(napi_get_value_double(env, args[i], &result));
        return result;
    };
    const double width = number(1), height = number(2);
    const auto format = stringValue(env, args[3]);
    const auto filter = stringValue(env, args[4]);
    const double brightness = number(5), contrast = number(6), saturation = number(7);
    void *data = nullptr;
    size_t bytes = 0;
    check(napi_get_arraybuffer_info(env, args[0], &data, &bytes));
    job.preview.emplace(static_cast<const uint8_t *>(data), bytes, width, height, format, filter,
                        brightness, contrast, saturation);
}

void execute(napi_env, void *data)
{
    auto &job = *static_cast<Work *>(data);
    try {
        if (job.preview) job.rgba = job.preview->render();
        else cutleaf::render(job.request);
    } catch (const std::exception &error) {
        job.error = error.what();
        OH_LOG_Print(LOG_APP, LOG_ERROR, 0, "Cutleaf", "Render failed: %{public}s", job.error.c_str());
    }
}

void complete(napi_env env, napi_status status, void *data)
{
    std::unique_ptr<Work> job(static_cast<Work *>(data));
    napi_value result;
    if (status == napi_ok && job->error.empty()) {
        if (job->preview) {
            void *buffer = nullptr;
            status = napi_create_arraybuffer(env, job->rgba.size(), &buffer, &result);
            if (status == napi_ok && buffer) std::memcpy(buffer, job->rgba.data(), job->rgba.size());
            else job->error = "Cannot allocate preview buffer";
        } else {
            status = napi_get_undefined(env, &result);
        }
    }
    if (status == napi_ok && job->error.empty()) {
        napi_resolve_deferred(env, job->deferred, result);
    } else {
        napi_value message;
        if (job->error.empty()) job->error = "Render cancelled";
        napi_create_string_utf8(env, job->error.c_str(), NAPI_AUTO_LENGTH, &message);
        napi_create_error(env, nullptr, message, &result);
        napi_reject_deferred(env, job->deferred, result);
    }
    napi_delete_async_work(env, job->handle);
}

napi_value queue(napi_env env, napi_callback_info info, bool preview)
{
    auto job = std::make_unique<Work>();
    napi_value name, promise;
    try {
        check(napi_create_promise(env, &job->deferred, &promise));
        if (preview) readFrame(env, info, *job);
        else readRequest(env, info, job->request);
        check(napi_create_string_utf8(env, preview ? "Cutleaf preview" : "Cutleaf export", NAPI_AUTO_LENGTH, &name));
        check(napi_create_async_work(env, nullptr, name, execute, complete, job.get(), &job->handle));
        check(napi_queue_async_work(env, job->handle));
        job.release(); // complete owns this until the worker resolves or rejects.
        return promise;
    } catch (const std::exception &error) {
        if (job->handle) napi_delete_async_work(env, job->handle);
        if (preview && job->deferred) {
            napi_value message, reason;
            napi_create_string_utf8(env, error.what(), NAPI_AUTO_LENGTH, &message);
            napi_create_error(env, nullptr, message, &reason);
            napi_reject_deferred(env, job->deferred, reason);
            return promise;
        }
        napi_throw_error(env, nullptr, error.what());
        return nullptr;
    }
}

napi_value render(napi_env env, napi_callback_info info)
{
    return queue(env, info, false);
}

napi_value gradeFrame(napi_env env, napi_callback_info info)
{
    return queue(env, info, true);
}

napi_value init(napi_env env, napi_value exports)
{
    napi_property_descriptor methods[] = {
        {"render", nullptr, render, nullptr, nullptr, nullptr, napi_default, nullptr},
        {"gradeFrame", nullptr, gradeFrame, nullptr, nullptr, nullptr, napi_default, nullptr}
    };
    napi_define_properties(env, exports, 2, methods);
    return exports;
}
} // namespace

NAPI_MODULE(cutleaf, init)
