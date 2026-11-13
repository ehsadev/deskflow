/*
 * DeskFlow browser push client.
 *
 * Responsibilities:
 *   - register `/sw.js` and report an honest capability status
 *   - ask for notification permission only after an explicit click
 *   - create/destroy the PushSubscription and mirror it to the server
 *
 * The VAPID public key arrives on the settings panel as a data attribute. The
 * private key never exists in the browser, and is never sent by any endpoint.
 */
(function () {
  "use strict";

  // A second script tag must not double-bind handlers.
  if (window.__deskflowPushInitialized) {
    return;
  }
  window.__deskflowPushInitialized = true;

  var root = document.getElementById("web-push-settings");
  if (!root) {
    return;
  }

  var config = {
    vapidKey: root.getAttribute("data-vapid-public-key") || "",
    subscribeUrl: root.getAttribute("data-subscribe-url") || "",
    unsubscribeUrl: root.getAttribute("data-unsubscribe-url") || "",
    workerUrl: root.getAttribute("data-sw-url") || "/sw.js",
    csrf: root.getAttribute("data-csrf") || "",
    configured: root.getAttribute("data-configured") === "1",
  };

  var statusEl = root.querySelector("[data-push-status]");
  var feedbackEl = root.querySelector("[data-push-feedback]");
  var enableBtn = root.querySelector("[data-push-enable]");
  var disableBtn = root.querySelector("[data-push-disable]");

  if (!statusEl || !enableBtn || !disableBtn) {
    return;
  }

  function isSupported() {
    return (
      "serviceWorker" in navigator &&
      "PushManager" in window &&
      "Notification" in window
    );
  }

  function permission() {
    if (!("Notification" in window)) {
      return "unsupported";
    }
    return Notification.permission; // "default" | "granted" | "denied"
  }

  function setStatus(text) {
    statusEl.textContent = text;
  }

  function setFeedback(text, isError) {
    if (!feedbackEl) {
      return;
    }
    feedbackEl.textContent = text || "";
    feedbackEl.className = isError ? "small error" : "small muted";
  }

  function showButtons(state) {
    // state: "on" | "off" | "unavailable" | "blocked"
    // "blocked" hides both: enabling would fail instantly, and offering the
    // click would be a dead end until the user changes browser settings.
    enableBtn.hidden = state !== "off";
    disableBtn.hidden = state !== "on";
    enableBtn.disabled = state === "unavailable";
  }

  function csrfToken() {
    if (config.csrf && config.csrf !== "NOTPROVIDED") {
      return config.csrf;
    }
    var match = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return match ? decodeURIComponent(match[1]) : "";
  }

  /** base64url (VAPID public key) -> Uint8Array for applicationServerKey. */
  function decodeBase64Url(value) {
    var normalized = value.replace(/-/g, "+").replace(/_/g, "/");
    var padding = normalized.length % 4;
    if (padding > 0) {
      normalized += "====".slice(padding);
    }
    var binary = window.atob(normalized);
    var bytes = new Uint8Array(binary.length);
    for (var i = 0; i < binary.length; i += 1) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes;
  }

  function sendJson(url, body) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": csrfToken(),
        Accept: "application/json",
      },
      body: JSON.stringify(body),
    });
  }

  function serialize(subscription) {
    var json = subscription.toJSON ? subscription.toJSON() : null;
    var keys = (json && json.keys) || {};
    return {
      endpoint: subscription.endpoint,
      keys: {
        p256dh: keys.p256dh || "",
        auth: keys.auth || "",
      },
    };
  }

  function registerWorker() {
    return navigator.serviceWorker.register(config.workerUrl, { scope: "/" });
  }

  async function existingSubscription() {
    var registration = await navigator.serviceWorker.ready;
    return registration.pushManager.getSubscription();
  }

  async function publishSubscription(subscription) {
    var payload = serialize(subscription);
    if (!payload.keys.p256dh || !payload.keys.auth) {
      throw new Error("The browser returned an incomplete subscription.");
    }
    var response = await sendJson(config.subscribeUrl, payload);
    if (!response.ok) {
      throw new Error("The server rejected this subscription.");
    }
  }

  async function enable() {
    setFeedback("");
    if (!isSupported()) {
      setStatus("This browser does not support web push.");
      showButtons("unavailable");
      return;
    }
    if (!config.vapidKey) {
      setFeedback(
        "Web push is not configured on this server. Ask an administrator to set the VAPID keys.",
        true
      );
      return;
    }

    enableBtn.disabled = true;
    try {
      // Permission is requested here, and only here: a click.
      var result = await Notification.requestPermission();
      if (result !== "granted") {
        setStatus(
          result === "denied"
            ? "Blocked. Allow notifications for this site in your browser settings, then reload."
            : "Notifications were not enabled."
        );
        showButtons("off");
        setFeedback(
          result === "denied"
            ? "Your browser has blocked notifications for DeskFlow."
            : "Permission was dismissed.",
          result === "denied"
        );
        return;
      }

      await registerWorker();
      var subscription = await existingSubscription();
      if (!subscription) {
        subscription = await (
          await navigator.serviceWorker.ready
        ).pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: decodeBase64Url(config.vapidKey),
        });
      }
      await publishSubscription(subscription);

      setStatus("Enabled on this browser.");
      showButtons("on");
      setFeedback("This browser will receive real-time notifications.");
    } catch (error) {
      var message =
        error && error.name === "NotAllowedError"
          ? "The browser refused to create a subscription for this site."
          : "Could not enable browser notifications. Check your connection and try again.";
      setFeedback(message, true);
      showButtons(permission() === "granted" ? "off" : "off");
      setStatus("Not enabled on this browser.");
    } finally {
      enableBtn.disabled = false;
    }
  }

  async function disable() {
    setFeedback("");
    disableBtn.disabled = true;
    try {
      var subscription = await existingSubscription();
      if (subscription) {
        var response = await sendJson(config.unsubscribeUrl, {
          endpoint: subscription.endpoint,
        });
        if (!response.ok) {
          throw new Error("rejected");
        }
        // Drop it in the browser too, so the page and the server agree.
        await subscription.unsubscribe();
      }
      setStatus("Not enabled on this browser.");
      showButtons("off");
      setFeedback("This browser will no longer receive push notifications.");
    } catch (error) {
      setFeedback(
        "Could not disable browser notifications. Check your connection and try again.",
        true
      );
    } finally {
      disableBtn.disabled = false;
    }
  }

  /** Re-upload an existing browser subscription so the server never drifts. */
  async function synchronize() {
    try {
      var subscription = await existingSubscription();
      if (subscription) {
        await publishSubscription(subscription);
        setStatus("Enabled on this browser.");
        showButtons("on");
        return;
      }
    } catch (error) {
      // A stale subscription or an offline start must not break the page.
    }
    setStatus("Not enabled on this browser.");
    showButtons("off");
  }

  enableBtn.addEventListener("click", enable);
  disableBtn.addEventListener("click", disable);

  if (!config.configured) {
    setStatus("Web push is not configured on this server.");
    showButtons("unavailable");
    return;
  }

  if (!isSupported()) {
    setStatus("This browser does not support web push notifications.");
    showButtons("unavailable");
    return;
  }

  if (permission() === "denied") {
    setStatus(
      "Blocked. Allow notifications for this site in your browser settings to receive them."
    );
    showButtons("blocked");
    return;
  }

  if (permission() === "granted") {
    // Already allowed: reconcile browser and server state silently.
    synchronize();
  } else {
    setStatus("Not enabled on this browser.");
    showButtons("off");
  }
})();
