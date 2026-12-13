# Sourced by every check that starts a browser or a window (.conductor-check, avatar/,
# window/), so each one stays off the NVIDIA card however it is run. Software rendering
# never needs the card, but each of these opens its driver and wakes a suspended card
# (traced 2026-10-16): Chromium's Vulkan loader, WebKit's and Xvfb's EGL through
# 10_nvidia.json, and GStreamer's plugin scan, which loads nvcodec and starts CUDA.
export VK_LOADER_DRIVERS_DISABLE='*nvidia*'
mesa_egl=/usr/share/glvnd/egl_vendor.d/50_mesa.json
[ ! -f "$mesa_egl" ] || export __EGL_VENDOR_LIBRARY_FILENAMES="$mesa_egl"
# Each window check gets a fresh XDG_CACHE_HOME, so GStreamer would rescan every plugin per
# window; one registry for the checks scans once.
export GST_REGISTRY="${XDG_CACHE_HOME:-$HOME/.cache}/pronis/gate/gst-registry.bin"
