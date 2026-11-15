/*
 * DeskFlow service worker — Web Push display and click handling.
 *
 * Served from the site root (`/sw.js`) so its scope covers the whole
 * application. Deliberately dependency-free: no build step, no bundler.
 *
 * Payload contract, written by apps/notifications/providers/webpush.py:
 *   { "title": str, "body": str, "url": str, "notification_id": str }
 *
 * The URL is treated as untrusted input. A notification is shown to the user in
 * a privileged browser surface, so a crafted push (a compromised server, a
 * mistyped provider) must not be able to open an arbitrary site from it.
 */
"use strict";

var DEFAULT_TITLE = "DeskFlow";
var DEFAULT_BODY = "You have a new notification.";
var FALLBACK_URL = "/notifications/";
var MAX_TITLE = 120;
var MAX_BODY = 500;

/**
 * Reduce an arbitrary value to a same-origin path.
 * Anything absolute, protocol-relative, javascript:, or data: falls back.
 */
function safeUrl(raw) {
  if (typeof raw !== "string" || raw.length === 0) {
    return FALLBACK_URL;
  }
  try {
    var url = new URL(raw, self.location.origin);
    if (url.origin !== self.location.origin) {
      return FALLBACK_URL;
    }
    if (url.protocol !== "https:" && url.protocol !== "http:") {
      return FALLBACK_URL;
    }
    // Path only: never echo an attacker-controlled host back to the user.
    return url.pathname + url.search + url.hash;
  } catch (error) {
    return FALLBACK_URL;
  }
}

function truncate(value, limit) {
  if (typeof value !== "string") {
    return "";
  }
  return value.length > limit ? value.slice(0, limit) : value;
}

/** Parse the push body, tolerating text-only and malformed payloads. */
function readPayload(event) {
  if (!event.data) {
    return {};
  }
  try {
    var parsed = event.data.json();
    return parsed && typeof parsed === "object" ? parsed : {};
  } catch (error) {
    try {
      var text = event.data.text();
      return text ? { body: text } : {};
    } catch (nested) {
      return {};
    }
  }
}

self.addEventListener("push", function (event) {
  var payload = readPayload(event);

  var title = truncate(payload.title, MAX_TITLE) || DEFAULT_TITLE;
  var body = truncate(payload.body, MAX_BODY) || DEFAULT_BODY;
  var url = safeUrl(payload.url);
  var id = payload.notification_id;

  var options = {
    body: body,
    data: { url: url },
    // Replacing by notification id keeps one browser banner per notification
    // even when several devices or retries fire.
    tag: typeof id === "string" && id ? "deskflow-" + id : undefined,
    renotify: false,
  };

  event.waitUntil(self.registration.showNotification(title, options));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();

  var data = event.notification.data || {};
  var target = safeUrl(data.url);

  event.waitUntil(
    (async function () {
      var clientList = await self.clients.matchAll({
        type: "window",
        includeUncontrolled: true,
      });

      for (var i = 0; i < clientList.length; i += 1) {
        var client = clientList[i];
        var sameOrigin = false;
        try {
          sameOrigin = new URL(client.url).origin === self.location.origin;
        } catch (error) {
          sameOrigin = false;
        }
        if (!sameOrigin) {
          continue;
        }
        if ("focus" in client) {
          await client.focus();
        }
        if ("navigate" in client) {
          try {
            await client.navigate(target);
          } catch (error) {
            // A client that is mid-navigation rejects `navigate`; focusing the
            // existing window is still the right outcome.
          }
        }
        return;
      }

      await self.clients.openWindow(target);
    })()
  );
});
