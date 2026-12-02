(function () {
    const MAX_TOPUP_AMOUNT = 1000000;
    let balanceElement = null;
    let dialogBalanceElement = null;
    let currentDialog = null;
    let balanceValue = null;

    function formatCoins(balance) {
        return new Intl.NumberFormat("en-US").format(balance);
    }

    function createElement(tag, className, text) {
        const element = document.createElement(tag);
        if (className) {
            element.className = className;
        }
        if (text !== undefined) {
            element.textContent = text;
        }
        return element;
    }

    function updateBalance(balance) {
        if (!Number.isSafeInteger(balance) || balance < 0) {
            console.error("Received an invalid wallet balance.");
            return;
        }
        balanceValue = balance;
        if (balanceElement) {
            balanceElement.textContent = formatCoins(balance);
        }
        if (dialogBalanceElement) {
            dialogBalanceElement.textContent = formatCoins(balance);
        }
    }

    function setAvatar(element, avatarUrl) {
        element.replaceChildren();
        element.classList.remove("has-image");
        if (typeof avatarUrl !== "string" || !avatarUrl.startsWith("/api/users/")) {
            return;
        }
        const image = createElement("img", "avatar-image");
        image.alt = "";
        image.src = avatarUrl;
        element.classList.add("has-image");
        element.append(image);
    }

    async function requestJson(path, options = {}) {
        const response = await fetch(path, {
            credentials: "same-origin",
            cache: "no-store",
            ...options
        });
        const data = await response.json();
        if (!response.ok) {
            if (response.status === 401) {
                window.location.replace("/login");
            }
            throw new Error(
                typeof data.detail === "string"
                    ? data.detail
                    : "Request failed"
            );
        }
        return data;
    }

    function createRequestId() {
        if (window.crypto?.randomUUID) {
            return window.crypto.randomUUID();
        }
        if (!window.crypto?.getRandomValues) {
            throw new Error("Secure request IDs are unavailable.");
        }

        const bytes = new Uint8Array(16);
        window.crypto.getRandomValues(bytes);
        bytes[6] = (bytes[6] & 0x0f) | 0x40;
        bytes[8] = (bytes[8] & 0x3f) | 0x80;
        const hex = [...bytes].map((byte) => byte.toString(16).padStart(2, "0"));
        return [
            hex.slice(0, 4).join(""),
            hex.slice(4, 6).join(""),
            hex.slice(6, 8).join(""),
            hex.slice(8, 10).join(""),
            hex.slice(10, 16).join("")
        ].join("-");
    }

    function unmount() {
        if (currentDialog) {
            currentDialog.close();
            currentDialog.remove();
            currentDialog = null;
        }
        balanceElement = null;
        dialogBalanceElement = null;
        balanceValue = null;
    }

    function mount(container, user, onLogout) {
        unmount();
        container.replaceChildren();

        const wallet = createElement("div", "wallet-display");
        wallet.setAttribute("aria-label", "Virtual coin wallet");
        wallet.append(createElement("span", "wallet-icon", "🪙"));
        balanceElement = createElement("span", "wallet-balance", "Loading…");
        wallet.append(balanceElement);

        const topupButton = createElement("button", "wallet-topup", "+");
        topupButton.type = "button";
        topupButton.setAttribute("aria-label", "Add Coins");
        wallet.append(topupButton);

        const profile = createElement("a", "user-profile");
        profile.href = "/profile";
        profile.setAttribute("aria-label", "Edit profile");
        const avatar = createElement("span", "avatar");
        avatar.setAttribute("aria-hidden", "true");
        setAvatar(avatar, user.avatar_url);
        const username = createElement("span", "username", user.username);
        profile.append(avatar, username);

        const logoutButton = createElement(
            "button",
            "btn btn-outline btn-small",
            "Logout"
        );
        logoutButton.type = "button";
        container.append(wallet, profile, logoutButton);

        const dialog = createElement("dialog", "wallet-dialog");
        dialog.setAttribute("aria-labelledby", "walletDialogTitle");
        const form = createElement("form", "wallet-dialog-form");
        const title = createElement("h2", "", "Add Coins");
        title.id = "walletDialogTitle";
        const balanceRow = createElement("p", "wallet-dialog-balance");
        dialogBalanceElement = createElement("strong", "", "Loading…");
        balanceRow.replaceChildren(
            document.createTextNode("Current Balance: "),
            dialogBalanceElement
        );

        const label = createElement("label", "", "Amount");
        label.htmlFor = "walletTopupAmount";
        const amountInput = createElement("input", "wallet-amount-input");
        amountInput.id = "walletTopupAmount";
        amountInput.name = "amount";
        amountInput.type = "text";
        amountInput.inputMode = "numeric";
        amountInput.pattern = "[0-9]+";
        amountInput.maxLength = String(MAX_TOPUP_AMOUNT).length;
        amountInput.autocomplete = "off";
        amountInput.required = true;
        amountInput.setAttribute(
            "aria-describedby",
            "walletTopupHint walletTopupFeedback"
        );
        const hint = createElement(
            "small",
            "wallet-topup-hint",
            `Enter a positive whole number (maximum ${formatCoins(MAX_TOPUP_AMOUNT)}).`
        );
        hint.id = "walletTopupHint";

        const feedback = createElement("p", "wallet-topup-feedback");
        feedback.id = "walletTopupFeedback";
        feedback.setAttribute("role", "status");
        const actions = createElement("div", "wallet-dialog-actions");
        const cancelButton = createElement(
            "button",
            "btn btn-outline",
            "Cancel"
        );
        cancelButton.type = "button";
        const confirmButton = createElement(
            "button",
            "btn btn-primary",
            "Confirm"
        );
        confirmButton.type = "submit";
        actions.append(cancelButton, confirmButton);
        form.append(title, balanceRow, label, amountInput, hint, feedback, actions);
        dialog.append(form);
        document.body.append(dialog);
        currentDialog = dialog;

        topupButton.addEventListener("click", () => {
            feedback.textContent = "";
            feedback.classList.remove("error");
            amountInput.value = "";
            if (!dialog.open) {
                dialog.showModal();
            }
            amountInput.focus();
        });
        cancelButton.addEventListener("click", () => dialog.close());

        let pendingRequestId = null;
        let pendingAmount = null;
        form.addEventListener("submit", async (event) => {
            event.preventDefault();
            const amount = Number(amountInput.value);
            if (
                !/^[0-9]+$/.test(amountInput.value)
                || !Number.isSafeInteger(amount)
                || amount < 1
                || amount > MAX_TOPUP_AMOUNT
            ) {
                feedback.textContent =
                    `Enter a whole number between 1 and ${formatCoins(MAX_TOPUP_AMOUNT)}.`;
                feedback.classList.add("error");
                return;
            }

            confirmButton.disabled = true;
            feedback.textContent = "Adding demo Coins…";
            feedback.classList.remove("error");
            try {
                if (pendingAmount !== amount) {
                    pendingRequestId = null;
                }
                pendingRequestId = pendingRequestId || createRequestId();
                pendingAmount = amount;
                const result = await requestJson("/api/wallet/topups", {
                    method: "POST",
                    headers: {
                        "Content-Type": "application/json",
                        "X-Requested-With": "XMLHttpRequest"
                    },
                    body: JSON.stringify({
                        amount,
                        request_id: pendingRequestId
                    })
                });
                updateBalance(result.balance);
                pendingRequestId = null;
                pendingAmount = null;
                amountInput.value = "";
                feedback.textContent = result.duplicate
                    ? "This top-up was already applied."
                    : "Demo Coins added successfully.";
            } catch (error) {
                feedback.textContent = error.message;
                feedback.classList.add("error");
            } finally {
                confirmButton.disabled = false;
            }
        });

        logoutButton.addEventListener("click", async () => {
            logoutButton.disabled = true;
            try {
                await requestJson("/api/auth/logout", {
                    method: "POST",
                    headers: {
                        "X-Requested-With": "XMLHttpRequest"
                    }
                });
                unmount();
                if (typeof onLogout === "function") {
                    onLogout();
                } else {
                    window.location.replace("/");
                }
            } catch (error) {
                alert(error.message || "Unable to logout. Please try again.");
                logoutButton.disabled = false;
            }
        });

        requestJson("/api/wallet/balance")
            .then((result) => updateBalance(result.balance))
            .catch((error) => {
                if (balanceElement) {
                    balanceElement.textContent = "Unavailable";
                }
                if (dialogBalanceElement) {
                    dialogBalanceElement.textContent = "Unavailable";
                }
                console.error("Wallet balance request failed:", error);
            });
    }

    window.WalletHeader = {
        mount,
        unmount,
        updateBalance,
        setAvatar,
        getBalance: () => balanceValue
    };
})();
