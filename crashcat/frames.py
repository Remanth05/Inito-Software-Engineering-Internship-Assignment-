"""App-frame classification and normalization across releases.

Intentionally app-agnostic: never hardcodes a specific app package name so
reports from any Android, JVM, or mobile codebase behave the same way.
"""

from __future__ import annotations

import re

# Standard runtime, OS, and ubiquitous third-party libraries.
NON_APP_PREFIXES = (
    # JVM / JDK / Kotlin stdlib
    "java.",
    "javax.",
    "jdk.",
    "sun.",
    "com.sun.",
    "org.w3c.",
    "org.xml.",
    "org.json.",
    "org.ietf.",
    "kotlin.",
    "kotlinx.",
    "dalvik.",
    "libcore.",
    # Android platform & Jetpack
    "android.",
    "androidx.",
    "com.android.",
    "com.google.android.",
    # Common third-party mobile libraries
    "okhttp3.",
    "okio.",
    "retrofit2.",
    "com.squareup.",
    "com.google.gson.",
    "com.google.common.",
    "com.google.firebase.",
    "com.google.protobuf.",
    "com.fasterxml.jackson.",
    "io.reactivex.",
    "io.ktor.",
    "io.grpc.",
    "io.realm.",
    "io.sentry.",
    "io.netty.",
    "org.apache.",
    "org.jetbrains.",
    "org.slf4j.",
    "org.greenrobot.",
    "org.chromium.",
    "com.bumptech.glide.",
    "com.facebook.",
    "com.airbnb.lottie.",
    "com.crashlytics.",
    "coil.",
    "dagger.",
    "hilt.",
    "timber.",
)

# Universal dispatch/entry-point frames that carry no issue-specific signal.
NOISE_FRAMES = frozenset(
    {
        "android.app.ActivityThread.main",
        "android.os.Looper.loop",
        "android.os.Looper.loopOnce",
        "android.os.Handler.dispatchMessage",
        "android.os.Handler.handleCallback",
        "android.view.Choreographer.doFrame",
        "android.view.Choreographer.doCallbacks",
        "android.view.Choreographer$CallbackRecord.run",
        "android.view.Choreographer$FrameDisplayEventReceiver.run",
        "android.view.View.performClick",
        "android.view.View.performClickInternal",
        "android.view.View$PerformClick.run",
        "android.view.View.layout",
        "android.view.ViewGroup.layout",
        "java.lang.reflect.Method.invoke",
        "java.lang.Thread.run",
        "java.util.concurrent.ThreadPoolExecutor.runWorker",
        "java.util.concurrent.ThreadPoolExecutor$Worker.run",
        "com.android.internal.os.RuntimeInit$MethodAndArgsCaller.run",
        "com.android.internal.os.ZygoteInit.main",
    }
)

# Kotlin/Java compiler-generated numeric lambda & coroutine suffixes:
#   EditorViewModel$onTextChanged$1.invokeSuspend -> EditorViewModel$onTextChanged.invokeSuspend
#   EditorFragment.onViewCreated$lambda$3 -> EditorFragment.onViewCreated$lambda
#   TagListKt$TagList$1$1.invoke -> TagListKt$TagList.invoke
NUMERIC_DOLLAR_RE = re.compile(r"\$\d+(?=\$|\\.|$)")
LAMBDA_SUFFIX_RE = re.compile(r"\$lambda\$\d+\b")
R8_LAMBDA_RE = re.compile(r"\$\$ExternalSyntheticLambda\d+|\$r8\$lambda\$[A-Za-z0-9_-]+")
ACCESS_BRIDGE_RE = re.compile(r"\.access\$[A-Za-z0-9_]+")
INLINED_DOLLAR_RE = re.compile(r"\$\$inlined\$[^.$]+")


def is_app_symbol(symbol: str) -> bool:
    if not symbol or symbol == "<anonymous>":
        return False
    # Ignore bare native/JS/unknown symbols without a package separator only if
    # they look like JVM class names; non-JVM frames are handled via fallback.
    return not symbol.startswith(NON_APP_PREFIXES)


def is_noise_symbol(symbol: str) -> bool:
    if symbol in NOISE_FRAMES:
        return True
    if symbol.startswith(
        (
            "kotlin.coroutines.",
            "kotlinx.coroutines.",
            "java.util.concurrent.ThreadPoolExecutor",
        )
    ):
        return True
    return False


def normalize_symbol(symbol: str) -> str:
    """Normalize volatile compiler-generated details while keeping real identity."""
    s = symbol.strip()
    s = R8_LAMBDA_RE.sub(".$lambda", s)
    s = LAMBDA_SUFFIX_RE.sub("$lambda", s)
    s = INLINED_DOLLAR_RE.sub("", s)
    s = NUMERIC_DOLLAR_RE.sub("", s)
    s = ACCESS_BRIDGE_RE.sub(".access", s)
    # Collapse repeated $ in edge cases like Foo$$Bar
    while "$$$" in s:
        s = s.replace("$$$", "$$")
    return s


def short_frame(symbol: str) -> str:
    """Return Class.method from a fully qualified symbol for display/titles."""
    parts = normalize_symbol(symbol).split(".")
    if len(parts) >= 2:
        cls = parts[-2]
        method = parts[-1]
        # Clean Kotlin coroutine/companion/lambda class markers for readable titles
        cls = cls.replace("$Companion", "")
        if "$" in cls and method in ("invokeSuspend", "invoke", "call", "run"):
            outer, inner = cls.split("$", 1)
            return f"{outer}.{inner}"
        if "$" in cls:
            outer = cls.split("$", 1)[0]
            return f"{outer}.{method}"
        if method == "$lambda":
            return cls
        return f"{cls}.{method}"
    return parts[-1] if parts else symbol


def collapse_recursion(frames: list[str], max_len: int = 8) -> list[str]:
    """Collapse repeated recursive call cycles so depth changes stay identical."""
    if not frames:
        return []
    # Deduplicate consecutive identical frames
    dedup: list[str] = []
    for f in frames:
        if not dedup or dedup[-1] != f:
            dedup.append(f)

    # Collapse repeating 2- or 3-frame cycles (e.g. A B A B A B -> A B)
    for period in (2, 3):
        out: list[str] = []
        i = 0
        while i < len(dedup):
            if (
                len(out) >= period
                and i + period <= len(dedup)
                and out[-period:] == dedup[i : i + period]
            ):
                i += period
            else:
                out.append(dedup[i])
                i += 1
        dedup = out

    return dedup[:max_len]


def is_generic_entry_frame(symbol: str) -> bool:
    """Frames too common to link two otherwise unrelated crashes on their own."""
    short = short_frame(symbol).lower()
    return short in {
        "mainactivity.oncreate",
        "mainactivity.onresume",
        "mainactivity.onstart",
        "app.oncreate",
        "application.oncreate",
        "baseactivity.oncreate",
        "basefragment.onviewcreated",
        "basefragment.onresume",
    }
