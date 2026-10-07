(function () {
    "use strict";

    function csrf() {
        var meta = document.querySelector('meta[name="csrf-token"]');
        return meta ? meta.getAttribute("content") || "" : "";
    }

    function bytesToBase64url(buffer) {
        var bytes = new Uint8Array(buffer);
        var binary = "";
        for (var i = 0; i < bytes.length; i += 1) {
            binary += String.fromCharCode(bytes[i]);
        }
        return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/g, "");
    }

    function base64urlToBytes(value) {
        var padded = String(value).replace(/-/g, "+").replace(/_/g, "/");
        while (padded.length % 4) {
            padded += "=";
        }
        var binary = atob(padded);
        var bytes = new Uint8Array(binary.length);
        for (var i = 0; i < binary.length; i += 1) {
            bytes[i] = binary.charCodeAt(i);
        }
        return bytes.buffer;
    }

    function prepareCreation(options) {
        options.challenge = base64urlToBytes(options.challenge);
        options.user.id = base64urlToBytes(options.user.id);
        (options.excludeCredentials || []).forEach(function (item) {
            item.id = base64urlToBytes(item.id);
        });
        return options;
    }

    function prepareRequest(options) {
        options.challenge = base64urlToBytes(options.challenge);
        (options.allowCredentials || []).forEach(function (item) {
            item.id = base64urlToBytes(item.id);
        });
        return options;
    }

    function credentialToJSON(credential) {
        var response = credential.response;
        var payload = {
            id: credential.id,
            rawId: bytesToBase64url(credential.rawId),
            type: credential.type,
            response: {
                clientDataJSON: bytesToBase64url(response.clientDataJSON)
            }
        };
        if (credential.authenticatorAttachment) {
            payload.authenticatorAttachment = credential.authenticatorAttachment;
        }
        if (response.attestationObject) {
            payload.response.attestationObject = bytesToBase64url(response.attestationObject);
        }
        if (response.authenticatorData) {
            payload.response.authenticatorData = bytesToBase64url(response.authenticatorData);
        }
        if (response.signature) {
            payload.response.signature = bytesToBase64url(response.signature);
        }
        if (response.userHandle && response.userHandle.byteLength) {
            payload.response.userHandle = bytesToBase64url(response.userHandle);
        }
        if (typeof response.getTransports === "function") {
            payload.response.transports = response.getTransports();
        }
        return payload;
    }

    function setStatus(text) {
        document.querySelectorAll("[data-passkey-status]").forEach(function (node) {
            node.textContent = text;
        });
    }

    function showError(error) {
        if (error && error.name === "NotAllowedError") {
            setStatus("Подтверждение отменено.");
            return;
        }
        setStatus((error && error.message) || "Не удалось подтвердить вход. Попробуйте ещё раз или войдите с паролем.");
    }

    function postJSON(url, body) {
        return fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: {
                "Content-Type": "application/json",
                Accept: "application/json",
                "X-CSRFToken": csrf()
            },
            body: JSON.stringify(body || {})
        }).then(function (response) {
            return response.json().catch(function () {
                return {};
            }).then(function (data) {
                if (!response.ok || data.ok === false) {
                    var failure = new Error(data.error || "Не удалось подтвердить вход. Попробуйте ещё раз или войдите с паролем.");
                    failure.status = response.status;
                    throw failure;
                }
                return data;
            });
        });
    }

    function passkeyName() {
        var input = document.querySelector("[data-passkey-name]");
        return input ? input.value : "";
    }

    function ceremony(optionsUrl, verifyUrl, prepare, create, waitingText) {
        setStatus(waitingText || "Подтвердите вход через Windows");
        return postJSON(optionsUrl, { name: passkeyName() }).then(function (data) {
            var method = create ? navigator.credentials.create : navigator.credentials.get;
            return method.call(navigator.credentials, { publicKey: prepare(data.publicKey) });
        }).then(function (credential) {
            if (!credential) {
                return null;
            }
            return postJSON(verifyUrl, { credential: credentialToJSON(credential), name: passkeyName() });
        });
    }

    function runLogin() {
        var box = document.querySelector('input[name="remember"]');
        var next = new URLSearchParams(window.location.search).get("next") || "";
        setStatus("Подтвердите вход через Windows");
        postJSON("/auth/webauthn/login/options", {})
            .then(function (data) {
                if (data.redirect) {
                    window.location.assign(data.redirect);
                    return null;
                }
                return navigator.credentials.get({ publicKey: prepareRequest(data.publicKey) });
            })
            .then(function (credential) {
                if (!credential) {
                    return null;
                }
                return postJSON("/auth/webauthn/login/verify", {
                    credential: credentialToJSON(credential),
                    remember: !!(box && box.checked),
                    next: next
                });
            })
            .then(function (data) {
                if (data && data.redirect) {
                    window.location.assign(data.redirect);
                }
            })
            .catch(showError);
    }

    function runRegister() {
        ceremony("/auth/webauthn/register/options", "/auth/webauthn/register/verify", prepareCreation, true)
            .then(function (data) {
                if (data && data.redirect) {
                    window.location.assign(data.redirect);
                }
            })
            .catch(showError);
    }

    function runRecover() {
        ceremony("/auth/webauthn/recover/options", "/auth/webauthn/recover/verify", prepareCreation, true)
            .then(function (data) {
                if (data && data.redirect) {
                    window.location.assign(data.redirect);
                }
            })
            .catch(showError);
    }

    function runStepUp() {
        ceremony(
            "/auth/webauthn/step-up/options",
            "/auth/webauthn/step-up/verify",
            prepareRequest,
            false,
            "Подтвердите своим Passkey"
        )
            .then(function (data) {
                if (data) {
                    setStatus("Подтверждено. Повторите действие.");
                }
            })
            .catch(showError);
    }

    function onClick(event) {
        var button = event.target.closest("[data-passkey-login], [data-passkey-register], [data-passkey-recover], [data-passkey-step-up]");
        if (!button) {
            return;
        }
        event.preventDefault();
        if (button.hasAttribute("data-passkey-login")) {
            runLogin();
        } else if (button.hasAttribute("data-passkey-register")) {
            runRegister();
        } else if (button.hasAttribute("data-passkey-recover")) {
            runRecover();
        } else {
            runStepUp();
        }
    }

    function boot() {
        if (document.documentElement.dataset.webauthnBound === "1") {
            return;
        }
        document.documentElement.dataset.webauthnBound = "1";
        document.addEventListener("click", onClick);
    }

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", boot);
    } else {
        boot();
    }
    document.addEventListener("opora:navigated", boot);
})();
