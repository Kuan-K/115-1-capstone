const roomId = window.location.pathname.split("/").pop();
const streamTitle = document.getElementById("streamTitle");
const streamHost = document.getElementById("streamHost");
const streamDescription = document.getElementById("streamDescription");
const streamRole = document.getElementById("streamRole");
const streamStatus = document.getElementById("streamStatus");
const streamMessage = document.getElementById("streamMessage");
const videoStage = document.getElementById("videoStage");
const videoPlaceholder = document.getElementById("videoPlaceholder");
const connectBtn = document.getElementById("connectBtn");
const screenShareBtn = document.getElementById("screenShareBtn");
const cameraBtn = document.getElementById("cameraBtn");
const microphoneBtn = document.getElementById("microphoneBtn");
const endStreamBtn = document.getElementById("endStreamBtn");
const chatConnectionStatus = document.getElementById("chatConnectionStatus");
const chatMessages = document.getElementById("chatMessages");
const chatFeedback = document.getElementById("chatFeedback");
const chatForm = document.getElementById("chatForm");
const chatInput = document.getElementById("chatInput");
const chatSendBtn = document.getElementById("chatSendBtn");
const giftToggleBtn = document.getElementById("giftToggleBtn");
const accountArea = document.getElementById("accountArea");
const giftPanel = document.getElementById("giftPanel");
const giftGrid = document.getElementById("giftGrid");
const giftOverlay = document.getElementById("giftOverlay");
const giftLeaderboard = document.getElementById("giftLeaderboard");
const leaderboardEmpty = document.getElementById("leaderboardEmpty");
const leaderboardEntries = document.getElementById("leaderboardEntries");
const streamMain = document.querySelector(".stream-main");
const streamRoomLayout = document.querySelector(".stream-room-layout");
const streamerUsername = document.getElementById("streamerUsername");
const streamerAvatar = document.querySelector(".streamer-avatar");
const viewerCount = document.getElementById("viewerCount");
const liveDuration = document.getElementById("liveDuration");
const subscribeBtn = document.getElementById("subscribeBtn");
const giftSubsBtn = document.getElementById("giftSubsBtn");
const shareStreamBtn = document.getElementById("shareStreamBtn");
const subscribeDialog = document.getElementById("subscribeDialog");
const subscribeForm = document.getElementById("subscribeForm");
const subscribeStreamer = document.getElementById("subscribeStreamer");
const subscribePrice = document.getElementById("subscribePrice");
const subscribeBalance = document.getElementById("subscribeBalance");
const subscribeFeedback = document.getElementById("subscribeFeedback");
const confirmSubscribeBtn = document.getElementById("confirmSubscribeBtn");
const cancelSubscribeBtn = document.getElementById("cancelSubscribeBtn");
const editStreamInfoBtn = document.getElementById("editStreamInfoBtn");
const streamInfoDialog = document.getElementById("streamInfoDialog");
const streamInfoForm = document.getElementById("streamInfoForm");
const streamInfoTitle = document.getElementById("streamInfoTitle");
const streamInfoDescription = document.getElementById("streamInfoDescription");
const streamInfoFeedback = document.getElementById("streamInfoFeedback");
const saveStreamInfoBtn = document.getElementById("saveStreamInfoBtn");
const cancelStreamInfoBtn = document.getElementById("cancelStreamInfoBtn");
const giftSubsDialog = document.getElementById("giftSubsDialog");
const giftSubsForm = document.getElementById("giftSubsForm");
const giftSubsStreamer = document.getElementById("giftSubsStreamer");
const giftSubsQuantity = document.getElementById("giftSubsQuantity");
const giftSubsFeedback = document.getElementById("giftSubsFeedback");
const giftSubsResult = document.getElementById("giftSubsResult");
const giftSubsTotal = document.getElementById("giftSubsTotal");
const giftSubsAssigned = document.getElementById("giftSubsAssigned");
const giftSubsPending = document.getElementById("giftSubsPending");
const confirmGiftSubsBtn = document.getElementById("confirmGiftSubsBtn");
const cancelGiftSubsBtn = document.getElementById("cancelGiftSubsBtn");

let room = null;
let roomDetails = null;
let currentUser = null;
let cameraEnabled = false;
let microphoneEnabled = false;
let screenShareEnabled = false;
let roomConnected = false;
let roomIsLive = false;
let endingRoom = false;
let chatSocket = null;
let chatReconnectTimer = null;
let chatReconnectAttempts = 0;
let chatStopped = false;
const chatMessageIds = new Set();
let giftCatalog = [];
let durationTimer = null;
let presenceTimer = null;
let serverTimeOffsetMs = 0;
let giftSubsRequestId = null;
let giftSubsBatchId = null;
let subscriptionRequestId = null;

async function requestJson(path, options = {}) {
    const response = await fetch(path, {
        credentials: "same-origin",
        ...options
    });
    const data = await response.json();

    if (!response.ok) {
        if (response.status === 401) {
            const returnTo = window.location.pathname.startsWith("/stream/")
                ? window.location.pathname
                : "/";
            window.location.replace(
                `/login?next=${encodeURIComponent(returnTo)}`
            );
        }
        throw new Error(
            typeof data.detail === "string"
                ? data.detail
                : "Request failed"
        );
    }

    return data;
}

function setSubscriptionState(isSubscribed, expiresAt = null) {
    roomDetails.is_subscribed = isSubscribed;
    subscribeBtn.textContent = isSubscribed
        ? "Subscribed"
        : `Subscribe · ${formatCoins(roomDetails.subscription_price)} / month`;
    subscribeBtn.disabled = isSubscribed;
    const activeUntil = expiresAt ?? roomDetails.subscription_expires_at;
    subscribeBtn.title = isSubscribed && Number.isSafeInteger(activeUntil)
        ? `Active until ${new Date(activeUntil * 1000).toLocaleDateString()}`
        : "";
    roomDetails.subscription_expires_at = activeUntil;
}

function formatCoins(value) {
    return new Intl.NumberFormat("en-US").format(value);
}

function renderViewerCount(count) {
    if (!Number.isSafeInteger(count) || count < 0) {
        return;
    }
    viewerCount.textContent = `${count} Viewers`;
}

function updateServerClock(serverNow) {
    if (Number.isFinite(serverNow)) {
        serverTimeOffsetMs = serverNow * 1000 - Date.now();
    }
}

function renderLiveDuration() {
    const startedAt = roomDetails?.started_at;
    if (!roomIsLive || !Number.isFinite(startedAt)) {
        return;
    }

    const elapsedSeconds = Math.max(
        0,
        Math.floor(
            (Date.now() + serverTimeOffsetMs - startedAt * 1000) / 1000
        )
    );
    const hours = Math.floor(elapsedSeconds / 3600);
    const minutes = Math.floor((elapsedSeconds % 3600) / 60);
    const seconds = elapsedSeconds % 60;
    liveDuration.textContent = [hours, minutes, seconds]
        .map((value) => String(value).padStart(2, "0"))
        .join(":");
    const now = Math.floor((Date.now() + serverTimeOffsetMs) / 1000);
    for (const item of chatMessages.querySelectorAll(".chat-message")) {
        const expiresAt = Number(item.dataset.subscriptionExpiresAt);
        if (Number.isSafeInteger(expiresAt) && expiresAt <= now) {
            const crown = item.querySelector(".chat-subscriber-crown");
            if (crown) {
                crown.hidden = true;
            }
        }
    }
}

function startDurationClock() {
    clearInterval(durationTimer);
    renderLiveDuration();
    if (roomIsLive && Number.isFinite(roomDetails?.started_at)) {
        durationTimer = window.setInterval(renderLiveDuration, 1000);
    }
}

function stopPresenceHeartbeat() {
    clearInterval(presenceTimer);
    presenceTimer = null;
}

function startPresenceHeartbeat() {
    stopPresenceHeartbeat();
    presenceTimer = window.setInterval(() => {
        if (!roomIsLive || !roomConnected) {
            return;
        }
        refreshViewerMetrics().catch((error) => {
            showMessage(error.message, true);
        });
    }, 15000);
}

async function refreshViewerMetrics(confirmPresence = false) {
    if (!roomIsLive) {
        return;
    }

    const options = confirmPresence
        ? {
            method: "POST",
            headers: {
                "X-Requested-With": "XMLHttpRequest"
            }
        }
        : {};
    const result = await requestJson(
        `/api/rooms/${roomId}/presence`,
        options
    );
    renderViewerCount(result.viewer_count);
    updateServerClock(result.server_now);
    renderLiveDuration();
    setSubscriptionState(
        result.is_subscribed,
        result.subscription_expires_at
    );
    if (confirmPresence && result.gift_assigned) {
        showMessage(
            "You received a gifted subscription for one month. No Coins were charged."
        );
    }
}

function makeRequestId() {
    if (window.crypto?.randomUUID) {
        return window.crypto.randomUUID();
    }
    if (!window.crypto?.getRandomValues) {
        throw new Error("Secure random IDs are not available in this browser.");
    }
    const bytes = new Uint8Array(16);
    window.crypto.getRandomValues(bytes);
    bytes[6] = (bytes[6] & 0x0f) | 0x40;
    bytes[8] = (bytes[8] & 0x3f) | 0x80;
    const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0"));
    return [
        hex.slice(0, 4).join(""),
        hex.slice(4, 6).join(""),
        hex.slice(6, 8).join(""),
        hex.slice(8, 10).join(""),
        hex.slice(10).join("")
    ].join("-");
}

function renderGiftSubscriptionResult(result) {
    giftSubsBatchId = result.batch_id;
    giftSubsTotal.textContent = String(result.total_gifted);
    giftSubsAssigned.textContent = String(result.assigned_immediately);
    giftSubsPending.textContent = String(result.pending_gifts);
    giftSubsResult.hidden = false;
}

function resetGiftSubsDialog(clearBatch = true) {
    giftSubsRequestId = null;
    if (clearBatch) {
        giftSubsBatchId = null;
    }
    giftSubsQuantity.disabled = false;
    giftSubsQuantity.value = "1";
    giftSubsFeedback.textContent = "";
    giftSubsFeedback.classList.remove("error");
    giftSubsResult.hidden = true;
    confirmGiftSubsBtn.disabled = false;
    confirmGiftSubsBtn.textContent = "Confirm";
}

async function openSubscriptionDialog() {
    subscribeStreamer.textContent = roomDetails.host_username;
    subscribePrice.textContent =
        `${formatCoins(roomDetails.subscription_price)} Coins / month`;
    subscribeBalance.textContent = "Loading…";
    subscribeFeedback.textContent = "";
    subscribeFeedback.classList.remove("error");
    confirmSubscribeBtn.disabled = true;
    subscribeDialog.showModal();
    try {
        const wallet = await requestJson("/api/wallet/balance");
        subscribeBalance.textContent = `${formatCoins(wallet.balance)} Coins`;
        confirmSubscribeBtn.disabled = false;
    } catch (error) {
        subscribeBalance.textContent = "Unavailable";
        subscribeFeedback.textContent = error.message;
        subscribeFeedback.classList.add("error");
    }
}

async function purchaseSubscription(event) {
    event.preventDefault();
    confirmSubscribeBtn.disabled = true;
    subscribeFeedback.textContent = "";
    subscribeFeedback.classList.remove("error");
    try {
        subscriptionRequestId = subscriptionRequestId || makeRequestId();
        const result = await requestJson(
            `/api/streamers/${roomDetails.host_user_id}/subscribe`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-Requested-With": "XMLHttpRequest"
                },
                body: JSON.stringify({
                    request_id: subscriptionRequestId
                })
            }
        );
        subscriptionRequestId = null;
        window.WalletHeader.updateBalance(result.balance);
        setSubscriptionState(result.is_subscribed, result.expires_at);
        subscribeDialog.close();
        showMessage(result.created
            ? "Subscription is active for one month."
            : "You are already subscribed to this channel.");
    } catch (error) {
        subscribeFeedback.textContent = error.message;
        subscribeFeedback.classList.add("error");
        confirmSubscribeBtn.disabled = false;
    }
}

function updateStreamInformation(title, description) {
    roomDetails.title = title;
    roomDetails.description = description;
    streamTitle.textContent = title;
    streamDescription.textContent = description;
    streamDescription.hidden = !description;
}

async function saveStreamInformation(event) {
    event.preventDefault();
    saveStreamInfoBtn.disabled = true;
    streamInfoFeedback.textContent = "";
    streamInfoFeedback.classList.remove("error");
    try {
        const result = await requestJson(`/api/rooms/${roomId}`, {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest"
            },
            body: JSON.stringify({
                title: streamInfoTitle.value,
                description: streamInfoDescription.value
            })
        });
        updateStreamInformation(result.title, result.description);
        streamInfoDialog.close();
        showMessage("Stream information updated.");
    } catch (error) {
        streamInfoFeedback.textContent = error.message;
        streamInfoFeedback.classList.add("error");
    } finally {
        saveStreamInfoBtn.disabled = false;
    }
}

function openGiftSubsDialog() {
    resetGiftSubsDialog();
    giftSubsStreamer.textContent = roomDetails.host_username;
    giftSubsQuantity.max = String(
        roomDetails.max_gift_subscriptions_per_request
    );
    giftSubsDialog.showModal();
}

async function sendGiftSubscriptions(event) {
    event.preventDefault();
    const quantity = Number(giftSubsQuantity.value);
    const maximum = Number(giftSubsQuantity.max);
    if (
        !Number.isInteger(quantity)
        || quantity < 1
        || quantity > maximum
    ) {
        giftSubsFeedback.textContent = `Enter a whole number from 1 to ${maximum}.`;
        giftSubsFeedback.classList.add("error");
        return;
    }

    if (!giftSubsRequestId) {
        try {
            giftSubsRequestId = makeRequestId();
        } catch (error) {
            giftSubsFeedback.textContent = error.message;
            giftSubsFeedback.classList.add("error");
            return;
        }
    }

    giftSubsQuantity.disabled = true;
    confirmGiftSubsBtn.disabled = true;
    giftSubsFeedback.textContent = "";
    giftSubsFeedback.classList.remove("error");
    try {
        const result = await requestJson(
            `/api/rooms/${roomId}/gift-subscriptions`,
            {
                method: "POST",
                headers: {
                    "Content-Type": "application/json",
                    "X-Requested-With": "XMLHttpRequest"
                },
                body: JSON.stringify({
                    quantity,
                    request_id: giftSubsRequestId
                })
            }
        );
        renderGiftSubscriptionResult(result);
        giftSubsFeedback.textContent = "Gift subscriptions sent.";
        confirmGiftSubsBtn.textContent = "Gift Sent";
    } catch (error) {
        giftSubsFeedback.textContent = error.message;
        giftSubsFeedback.classList.add("error");
        confirmGiftSubsBtn.disabled = false;
    }
}

async function shareStreamLink() {
    const shareUrl = `${window.location.origin}${window.location.pathname}`;
    try {
        if (navigator.clipboard?.writeText) {
            await navigator.clipboard.writeText(shareUrl);
        } else {
            const temporaryInput = document.createElement("textarea");
            temporaryInput.value = shareUrl;
            temporaryInput.setAttribute("readonly", "");
            temporaryInput.style.position = "fixed";
            temporaryInput.style.opacity = "0";
            document.body.append(temporaryInput);
            let copied;
            try {
                temporaryInput.select();
                copied = document.execCommand("copy");
            } finally {
                temporaryInput.remove();
            }
            if (!copied) {
                throw new Error("Clipboard access is unavailable.");
            }
        }
        shareStreamBtn.textContent = "Link Copied!";
        window.setTimeout(() => {
            shareStreamBtn.textContent = "Share";
        }, 2000);
    } catch (error) {
        showMessage(`Unable to copy stream link: ${error.message}`, true);
    }
}

function setStatus(message, state) {
    streamStatus.textContent = message;
    streamStatus.dataset.state = state;
}

function showMessage(message, isError = false) {
    streamMessage.textContent = message;
    streamMessage.classList.toggle("error", isError);
}

function setChatStatus(message, state) {
    chatConnectionStatus.textContent = message;
    chatConnectionStatus.dataset.state = state;
}

function showChatFeedback(message, isError = false) {
    chatFeedback.textContent = message;
    chatFeedback.classList.toggle("error", isError);
}

function setChatInputEnabled(enabled) {
    chatInput.disabled = !enabled;
    chatSendBtn.disabled = !enabled;
    giftToggleBtn.disabled = (
        !enabled
        || !roomIsLive
        || roomDetails?.role !== "viewer"
        || giftCatalog.length === 0
    );
}

const giftOverlayManager = new window.GiftOverlayManager(
    giftOverlay,
    () => showChatFeedback(
        "Gift animation queue is full. This gift was not shown on this device.",
        true
    )
);

function renderGiftCatalog(gifts) {
    giftCatalog = gifts;
    giftGrid.replaceChildren();

    for (const gift of gifts) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "gift-choice";
        button.setAttribute(
            "aria-label",
            `Send ${gift.name}, display price ${gift.display_price}`
        );

        const icon = document.createElement("span");
        icon.className = "gift-choice-icon";
        icon.textContent = gift.icon;
        icon.setAttribute("aria-hidden", "true");

        const name = document.createElement("span");
        name.className = "gift-choice-name";
        name.textContent = gift.name;

        const price = document.createElement("span");
        price.className = "gift-choice-price";
        price.textContent = String(gift.display_price);

        button.append(icon, name, price);
        button.addEventListener("click", () => sendGift(gift));
        giftGrid.append(button);
    }

    giftToggleBtn.hidden = roomDetails?.role !== "viewer";
    giftToggleBtn.disabled = (
        !roomIsLive
        || roomDetails?.role !== "viewer"
        || !chatSocket
        || chatSocket.readyState !== WebSocket.OPEN
    );
}

async function loadGiftCatalog() {
    const gifts = await requestJson("/api/gifts");
    renderGiftCatalog(gifts);
}

function sendGift(gift) {
    if (!chatSocket || chatSocket.readyState !== WebSocket.OPEN) {
        showChatFeedback("Chat is reconnecting. Please try again.", true);
        return;
    }

    const data = { gift_id: gift.id };
    if (window.crypto?.randomUUID) {
        data.request_id = window.crypto.randomUUID();
    }
    chatSocket.send(JSON.stringify({
        type: "gift.send",
        data
    }));
    showChatFeedback("");
}

function renderChatMessage(message) {
    const messageId = Number(message.id);
    if (
        !Number.isSafeInteger(messageId)
        || chatMessageIds.has(messageId)
        || typeof message.username !== "string"
        || typeof message.content !== "string"
    ) {
        return;
    }

    chatMessageIds.add(messageId);

    const item = document.createElement("li");
    item.className = "chat-message";
    item.dataset.messageId = String(messageId);
    item.dataset.userId = String(message.user_id);
    item.dataset.subscriptionExpiresAt =
        Number.isSafeInteger(message.subscription_expires_at)
            ? String(message.subscription_expires_at)
            : "";

    const header = document.createElement("div");
    header.className = "chat-message-header";
    const avatar = document.createElement("span");
    avatar.className = "avatar chat-message-avatar";
    avatar.setAttribute("aria-hidden", "true");
    window.WalletHeader.setAvatar(avatar, message.avatar_url);
    const username = document.createElement("span");
    username.className = "chat-message-username";
    username.textContent = message.username;
    const crown = document.createElement("span");
    crown.className = "chat-subscriber-crown";
    crown.textContent = "♛";
    crown.title = "Channel subscriber";
    crown.setAttribute("aria-label", "Channel subscriber");
    crown.hidden = message.is_subscriber !== true;

    const timestamp = document.createElement("time");
    timestamp.className = "chat-message-time";
    const createdAt = Number(message.created_at);
    if (Number.isFinite(createdAt)) {
        timestamp.dateTime = new Date(createdAt * 1000).toISOString();
        timestamp.textContent = new Date(createdAt * 1000)
            .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    }
    header.append(avatar, username, crown, timestamp);

    const content = document.createElement("p");
    content.className = "chat-message-content";
    content.textContent = message.content;
    item.append(header, content);

    const nextMessage = [...chatMessages.children].find(
        (existing) => Number(existing.dataset.messageId) > messageId
    );
    chatMessages.insertBefore(item, nextMessage || null);
    chatMessages.scrollTop = chatMessages.scrollHeight;
}

function updateChatSubscriberState(userId, isSubscriber, expiresAt = null) {
    for (const item of chatMessages.querySelectorAll(".chat-message")) {
        if (Number(item.dataset.userId) !== userId) {
            continue;
        }
        const crown = item.querySelector(".chat-subscriber-crown");
        if (crown) {
            crown.hidden = !isSubscriber;
            item.dataset.subscriptionExpiresAt =
                Number.isSafeInteger(expiresAt) ? String(expiresAt) : "";
        }
    }
}

function renderLeaderboard(entries) {
    if (!Array.isArray(entries)) {
        throw new Error("Invalid leaderboard data.");
    }

    leaderboardEntries.replaceChildren();
    leaderboardEmpty.hidden = entries.length > 0;
    for (const entry of entries) {
        if (
            !Number.isSafeInteger(entry.rank)
            || typeof entry.username !== "string"
            || !Number.isSafeInteger(entry.total_coins)
            || entry.total_coins < 0
        ) {
            continue;
        }

        const row = document.createElement("li");
        row.className = "leaderboard-entry";
        const rank = document.createElement("span");
        rank.className = "leaderboard-rank";
        rank.textContent = String(entry.rank);
        const username = document.createElement("span");
        username.className = "leaderboard-username";
        username.textContent = entry.username;
        const total = document.createElement("span");
        total.className = "leaderboard-total";
        total.textContent = `${new Intl.NumberFormat("en-US")
            .format(entry.total_coins)} Coins`;
        row.append(rank, username, total);
        leaderboardEntries.append(row);
    }
    leaderboardEmpty.hidden = leaderboardEntries.childElementCount > 0;
    giftLeaderboard.hidden = false;
}

async function loadLeaderboard() {
    const result = await requestJson(
        `/api/rooms/${roomId}/leaderboard`
    );
    renderLeaderboard(result.leaders);
}

async function loadChatHistory() {
    try {
        const messages = await requestJson(
            `/api/rooms/${roomId}/messages?limit=50`
        );
        messages.forEach(renderChatMessage);
    } catch (error) {
        showChatFeedback(error.message, true);
    }
}

function stopChat(message) {
    chatStopped = true;
    clearTimeout(chatReconnectTimer);
    chatReconnectTimer = null;
    setChatInputEnabled(false);
    giftPanel.hidden = true;
    giftToggleBtn.setAttribute("aria-expanded", "false");
    streamRoomLayout.classList.remove("gift-panel-open");
    streamMain.classList.remove("gift-panel-open");
    giftOverlayManager.clear();
    giftLeaderboard.hidden = true;
    leaderboardEntries.replaceChildren();
    setChatStatus(message, "ended");
    if (chatSocket && chatSocket.readyState < WebSocket.CLOSING) {
        chatSocket.close();
    }
    chatSocket = null;
}

function markStreamEnded() {
    roomIsLive = false;
    clearInterval(durationTimer);
    durationTimer = null;
    stopPresenceHeartbeat();
    setStatus("Ended", "ended");
    stopChat("This stream has ended.");
}

function scheduleChatReconnect() {
    if (chatStopped || !roomIsLive || chatReconnectTimer) {
        return;
    }

    const delay = Math.min(1000 * (2 ** chatReconnectAttempts), 30000);
    chatReconnectAttempts += 1;
    setChatStatus("Connection lost. Reconnecting...", "reconnecting");
    chatReconnectTimer = window.setTimeout(() => {
        chatReconnectTimer = null;
        connectChat();
    }, delay);
}

function connectChat() {
    if (!roomIsLive || chatStopped) {
        return;
    }
    if (
        chatSocket
        && chatSocket.readyState <= WebSocket.OPEN
    ) {
        return;
    }

    const socketUrl = new URL(`/ws/streams/${roomId}`, window.location.href);
    socketUrl.protocol = window.location.protocol === "https:"
        ? "wss:"
        : "ws:";
    setChatStatus("Connecting to chat...", "connecting");

    const socket = new WebSocket(socketUrl);
    chatSocket = socket;
    socket.addEventListener("open", () => {
        if (chatSocket !== socket) {
            return;
        }
        chatReconnectAttempts = 0;
        setChatStatus("Connected", "connected");
        setChatInputEnabled(true);
        showChatFeedback("");
        loadChatHistory();
        const confirmPresence = (
            roomConnected
            && roomDetails?.role === "viewer"
        );
        refreshViewerMetrics(confirmPresence).catch((error) => {
            showMessage(error.message, true);
        });
        loadLeaderboard().catch((error) => {
            showChatFeedback(error.message, true);
        });
    });
    socket.addEventListener("message", (event) => {
        let payload;
        try {
            payload = JSON.parse(event.data);
        } catch {
            showChatFeedback("Received an invalid chat event.", true);
            return;
        }

        if (payload.type === "chat.message") {
            renderChatMessage(payload);
        } else if (payload.type === "gift.received") {
            giftOverlayManager.enqueue(payload.data);
        } else if (payload.type === "gift.leaderboard") {
            if (payload.data?.stream_id === Number(roomId)) {
                renderLeaderboard(payload.data.leaders);
            }
        } else if (payload.type === "wallet.balance") {
            window.WalletHeader.updateBalance(payload.data?.balance);
        } else if (payload.type === "viewer.count") {
            if (payload.data?.stream_id === Number(roomId)) {
                renderViewerCount(payload.data.viewer_count);
            }
        } else if (payload.type === "subscription.updated") {
            if (
                payload.data?.streamer_id === roomDetails?.host_user_id
                && Number.isSafeInteger(payload.data?.subscriber_id)
            ) {
                updateChatSubscriberState(
                    payload.data.subscriber_id,
                    payload.data.is_subscribed === true,
                    payload.data.expires_at
                );
            }
            if (
                payload.data?.streamer_id === roomDetails?.host_user_id
                && payload.data?.subscriber_id === currentUser?.id
                && payload.data?.is_subscribed === true
            ) {
                setSubscriptionState(true, payload.data.expires_at);
            }
        } else if (payload.type === "stream.updated") {
            if (payload.data?.stream_id === Number(roomId)) {
                updateStreamInformation(
                    payload.data.title,
                    payload.data.description
                );
            }
        } else if (payload.type === "gift_subscriptions.completed") {
            if (payload.data?.sender_user_id === currentUser?.id) {
                renderGiftSubscriptionResult(payload.data);
                giftSubsFeedback.textContent = "Gift subscriptions sent.";
                giftSubsFeedback.classList.remove("error");
                if (!giftSubsDialog.open) {
                    showChatFeedback("Gift subscriptions sent.");
                }
            }
        } else if (payload.type === "gift_subscriptions.pending_assigned") {
            if (
                payload.data?.sender_user_id === currentUser?.id
                && payload.data?.batch_id === giftSubsBatchId
            ) {
                giftSubsPending.textContent = String(
                    payload.data.pending_gifts
                );
                if (!giftSubsDialog.open) {
                    showChatFeedback(
                        `${payload.data.pending_gifts} pending gifts remain.`
                    );
                }
            }
        } else if (payload.type === "stream.ended") {
            markStreamEnded();
        } else if (payload.type === "error") {
            if (payload.code === "insufficient_balance") {
                window.WalletHeader.updateBalance(payload.data?.balance);
                showChatFeedback("Insufficient Balance", true);
                return;
            }
            showChatFeedback(payload.message, true);
        }
    });
    socket.addEventListener("close", (event) => {
        if (chatSocket === socket) {
            chatSocket = null;
        }
        setChatInputEnabled(false);
        if (event.code === 4401) {
            chatStopped = true;
            clearTimeout(chatReconnectTimer);
            setChatStatus("Session expired. Redirecting to login...", "ended");
            const returnTo = window.location.pathname.startsWith("/stream/")
                ? window.location.pathname
                : "/";
            window.location.replace(
                `/login?next=${encodeURIComponent(returnTo)}`
            );
            return;
        }
        if (event.code === 4409) {
            markStreamEnded();
            return;
        }
        scheduleChatReconnect();
    });
}

function sendChatMessage(event) {
    event.preventDefault();
    const content = chatInput.value.trim();
    if (!content) {
        return;
    }
    if (!chatSocket || chatSocket.readyState !== WebSocket.OPEN) {
        showChatFeedback("Chat is reconnecting. Please try again.", true);
        return;
    }

    chatSocket.send(JSON.stringify({
        type: "chat.send",
        content
    }));
    chatInput.value = "";
    showChatFeedback("");
}

function removeTrack(track) {
    for (const element of track.detach()) {
        element.remove();
    }
}

function removeTrackElements(participant, source) {
    const participantSelector = CSS.escape(participant.identity);
    const sourceSelector = CSS.escape(String(source));
    const selector =
        `[data-participant="${participantSelector}"][data-source="${sourceSelector}"]`;

    videoStage.querySelectorAll(selector).forEach((element) => {
        element.remove();
    });
}

function attachTrack(track, participant, isLocal = false) {
    const source = track.source;
    const participantSelector = CSS.escape(participant.identity);
    const sourceSelector = CSS.escape(String(source));
    if (videoStage.querySelector(
        `[data-participant="${participantSelector}"][data-source="${sourceSelector}"]`
    )) {
        return;
    }

    const element = track.attach();
    element.autoplay = true;
    element.playsInline = true;
    element.dataset.participant = participant.identity;
    element.dataset.source = source;
    element.muted = isLocal;
    videoPlaceholder.hidden = true;
    videoStage.append(element);
}

async function markRoomLive() {
    if (roomIsLive) {
        return;
    }

    const started = await requestJson(`/api/rooms/${roomId}/start`, {
        method: "POST",
        headers: {
            "X-Requested-With": "XMLHttpRequest"
        }
    });
    roomDetails.started_at = started.started_at;
    updateServerClock(started.server_now);
    roomIsLive = true;
    endStreamBtn.hidden = false;
    setStatus("Live", "live");
    startDurationClock();
    refreshViewerMetrics().catch((error) => {
        showMessage(error.message, true);
    });
    if (roomConnected) {
        startPresenceHeartbeat();
    }
    showMessage("You are live. Share this room with your viewers.");
    setChatStatus("Stream is live. Connecting to chat...", "connecting");
    loadLeaderboard().catch((error) => {
        showChatFeedback(error.message, true);
    });
    connectChat();
}

function updateVideoPlaceholder() {
    videoPlaceholder.hidden = videoStage.querySelector("video") !== null;
}

function setupRoomEvents() {
    room
        .on(LivekitClient.RoomEvent.ParticipantConnected, () => {
            refreshViewerMetrics().catch((error) => {
                showMessage(error.message, true);
            });
        })
        .on(LivekitClient.RoomEvent.ParticipantDisconnected, () => {
            refreshViewerMetrics().catch((error) => {
                showMessage(error.message, true);
            });
        })
        .on(LivekitClient.RoomEvent.TrackSubscribed, (track, publication, participant) => {
            attachTrack(track, participant);
        })
        .on(LivekitClient.RoomEvent.LocalTrackPublished, (publication, participant) => {
            if (publication.track) {
                attachTrack(publication.track, participant, true);
            }
        })
        .on(LivekitClient.RoomEvent.TrackUnsubscribed, (track) => {
            removeTrack(track);
            updateVideoPlaceholder();
        })
        .on(LivekitClient.RoomEvent.TrackUnpublished, (publication, participant) => {
            if (publication.track) {
                removeTrack(publication.track);
            }
            updateVideoPlaceholder();
        })
        .on(LivekitClient.RoomEvent.LocalTrackUnpublished, (publication, participant) => {
            if (publication.track) {
                removeTrack(publication.track);
            }
            removeTrackElements(participant, publication.source);
            updateVideoPlaceholder();

            if (publication.source === LivekitClient.Track.Source.ScreenShare) {
                screenShareEnabled = false;
                screenShareBtn.textContent = "Share screen";
                showMessage(
                    "Screen sharing stopped. The live room is still open; you can share again."
                );
            }
            if (publication.source === LivekitClient.Track.Source.Camera) {
                cameraEnabled = false;
                cameraBtn.textContent = "Turn camera on";
            }
        })
        .on(LivekitClient.RoomEvent.Disconnected, () => {
            roomConnected = false;
            stopPresenceHeartbeat();
            if (!endingRoom) {
                setStatus("Disconnected", "disconnected");
                connectBtn.hidden = false;
                connectBtn.disabled = false;
                connectBtn.textContent = "Reconnect";
                screenShareBtn.hidden = true;
                cameraBtn.hidden = true;
                microphoneBtn.hidden = true;
                if (roomDetails?.role === "host") {
                    showMessage(
                        "Connection lost. The room remains listed until you end it."
                    );
                }
            }
        });
}

async function loadRoom() {
    if (!/^\d+$/.test(roomId)) {
        throw new Error("Invalid room ID");
    }

    currentUser = await requestJson("/api/auth/me");
    window.WalletHeader.mount(accountArea, currentUser, () => {
        window.location.replace("/");
    });
    roomDetails = await requestJson(`/api/rooms/${roomId}`);
    streamTitle.textContent = roomDetails.title;
    streamHost.textContent = `Streaming by ${roomDetails.host_username}`;
    streamDescription.textContent = roomDetails.description || "";
    streamDescription.hidden = !roomDetails.description;
    streamerUsername.textContent = roomDetails.host_username;
    window.WalletHeader.setAvatar(streamerAvatar, roomDetails.host_avatar_url);
    streamRole.textContent = roomDetails.role === "host"
        ? "YOU ARE THE HOST"
        : "LIVE STREAM";
    roomIsLive = roomDetails.status === "live";
    subscribeBtn.hidden = roomDetails.role === "host";
    giftSubsBtn.hidden = roomDetails.role === "host" || !roomIsLive;
    editStreamInfoBtn.hidden = roomDetails.role !== "host";
    giftSubsQuantity.max = String(
        roomDetails.max_gift_subscriptions_per_request
    );
    setSubscriptionState(
        roomDetails.is_subscribed,
        roomDetails.subscription_expires_at
    );
    updateServerClock(roomDetails.server_now);
    startDurationClock();
    if (roomIsLive) {
        setStatus("Live", "live");
    }
    connectBtn.textContent = roomDetails.role === "host"
        ? "Connect as host"
        : "Join stream";
    connectBtn.disabled = false;
    await loadChatHistory();
    await loadGiftCatalog();

    if (roomIsLive) {
        refreshViewerMetrics().catch((error) => {
            showMessage(error.message, true);
        });
        await loadLeaderboard();
        connectChat();
    } else if (roomDetails.role === "host") {
        setChatStatus("Chat opens when the stream goes live.", "waiting");
        setStatus("Room ready", "ready");
    } else {
        setStatus("Live", "live");
    }
}

async function connectToRoom() {
    if (!window.LivekitClient) {
        setStatus("SDK unavailable", "error");
        showMessage(
            "Unable to load LiveKit. Check your internet connection.",
            true
        );
        connectBtn.disabled = true;
        return;
    }

    connectBtn.disabled = true;
    showMessage("");

    try {
        const credentials = await requestJson(
            `/api/rooms/${roomId}/token`,
            {
                method: "POST",
                headers: {
                    "X-Requested-With": "XMLHttpRequest"
                }
            }
        );

        room = new LivekitClient.Room({
            adaptiveStream: true,
            dynacast: true
        });
        setupRoomEvents();
        setStatus("Connecting...", "connecting");
        await room.connect(credentials.server_url, credentials.token);
        roomConnected = true;

        if (credentials.role === "host") {
            screenShareBtn.hidden = false;
            cameraBtn.hidden = false;
            microphoneBtn.hidden = false;
            endStreamBtn.hidden = false;
            setStatus("Connected", "ready");
            showMessage(
                "Share your screen or turn on your camera to start the live stream."
            );
        } else {
            setStatus("Live", "live");
            startPresenceHeartbeat();
            refreshViewerMetrics(true).catch((error) => {
                showMessage(error.message, true);
            });
        }

        connectBtn.hidden = true;
    } catch (error) {
        if (room) {
            await room.disconnect();
            room = null;
        }
        setStatus("Not connected", "error");
        showMessage(error.message, true);
        connectBtn.disabled = false;
        if (roomDetails?.role === "host") {
            setStatus("Room ready", "ready");
        }
    }
}

async function toggleScreenShare() {
    if (!room || !roomConnected) {
        return;
    }

    screenShareBtn.disabled = true;
    showMessage("");

    try {
        if (screenShareEnabled) {
            await room.localParticipant.setScreenShareEnabled(false);
            screenShareEnabled = false;
            screenShareBtn.textContent = "Share screen";
            showMessage(
                "Screen sharing stopped. The live room is still open; you can share again."
            );
            return;
        }

        await room.localParticipant.setScreenShareEnabled(true, {
            audio: true
        });
        screenShareEnabled = true;
        screenShareBtn.textContent = "Stop sharing";
        await markRoomLive();
        showMessage(
            "For shared audio, choose a browser tab and enable its audio-sharing option."
        );
    } catch (error) {
        screenShareEnabled = Boolean(
            room.localParticipant.getTrackPublication(
                LivekitClient.Track.Source.ScreenShare
            )?.track
        );
        screenShareBtn.textContent = screenShareEnabled
            ? "Stop sharing"
            : "Share screen";
        showMessage(error.message, true);
    } finally {
        screenShareBtn.disabled = false;
    }
}

async function toggleCamera() {
    if (!room || !roomConnected) {
        return;
    }

    cameraBtn.disabled = true;
    try {
        if (cameraEnabled) {
            await room.localParticipant.setCameraEnabled(false);
            cameraEnabled = false;
            cameraBtn.textContent = "Turn camera on";
        } else {
            await room.localParticipant.setCameraEnabled(true);
            cameraEnabled = true;
            cameraBtn.textContent = "Turn camera off";
            await markRoomLive();
        }
    } catch (error) {
        cameraEnabled = Boolean(
            room.localParticipant.getTrackPublication(
                LivekitClient.Track.Source.Camera
            )?.track
        );
        cameraBtn.textContent = cameraEnabled
            ? "Turn camera off"
            : "Turn camera on";
        showMessage(error.message, true);
    } finally {
        cameraBtn.disabled = false;
    }
}

async function toggleMicrophone() {
    if (!room || !roomConnected) {
        return;
    }

    microphoneBtn.disabled = true;
    try {
        const nextEnabled = !microphoneEnabled;
        await room.localParticipant.setMicrophoneEnabled(nextEnabled);
        microphoneEnabled = nextEnabled;
        microphoneBtn.textContent = microphoneEnabled
            ? "Mute microphone"
            : "Enable microphone";
    } catch (error) {
        showMessage(error.message, true);
    } finally {
        microphoneBtn.disabled = false;
    }
}

async function endStream(message = "Your stream has ended.") {
    if (endingRoom) {
        return;
    }

    endingRoom = true;
    endStreamBtn.disabled = true;

    try {
        await requestJson(`/api/rooms/${roomId}/end`, {
            method: "POST",
            headers: {
                "X-Requested-With": "XMLHttpRequest"
            }
        });
        await room?.disconnect();
        room = null;
        roomConnected = false;
        roomIsLive = false;
        clearInterval(durationTimer);
        durationTimer = null;
        stopPresenceHeartbeat();
        stopChat("This stream has ended.");
        setStatus("Ended", "ended");
        showMessage(message);
        connectBtn.hidden = true;
        screenShareBtn.hidden = true;
        cameraBtn.hidden = true;
        microphoneBtn.hidden = true;
        endStreamBtn.hidden = true;
        for (const element of videoStage.querySelectorAll("video, audio")) {
            element.remove();
        }
        videoPlaceholder.hidden = false;
        videoPlaceholder.textContent = "This stream has ended.";
    } catch (error) {
        endingRoom = false;
        endStreamBtn.disabled = false;
        showMessage(error.message, true);
    }
}

connectBtn.addEventListener("click", connectToRoom);
screenShareBtn.addEventListener("click", toggleScreenShare);
cameraBtn.addEventListener("click", () => {
    toggleCamera().catch((error) => showMessage(error.message, true));
});
microphoneBtn.addEventListener("click", () => {
    toggleMicrophone().catch((error) => showMessage(error.message, true));
});
endStreamBtn.addEventListener("click", () => endStream());
chatForm.addEventListener("submit", sendChatMessage);
subscribeBtn.addEventListener("click", openSubscriptionDialog);
subscribeForm.addEventListener("submit", purchaseSubscription);
cancelSubscribeBtn.addEventListener("click", () => subscribeDialog.close());
editStreamInfoBtn.addEventListener("click", () => {
    streamInfoTitle.value = roomDetails.title;
    streamInfoDescription.value = roomDetails.description || "";
    streamInfoFeedback.textContent = "";
    streamInfoFeedback.classList.remove("error");
    streamInfoDialog.showModal();
});
streamInfoForm.addEventListener("submit", saveStreamInformation);
cancelStreamInfoBtn.addEventListener("click", () => streamInfoDialog.close());
giftSubsBtn.addEventListener("click", openGiftSubsDialog);
giftSubsForm.addEventListener("submit", sendGiftSubscriptions);
cancelGiftSubsBtn.addEventListener("click", () => giftSubsDialog.close());
giftSubsDialog.addEventListener("close", () => {
    resetGiftSubsDialog(false);
});
shareStreamBtn.addEventListener("click", shareStreamLink);
giftToggleBtn.addEventListener("click", () => {
    const expanded = giftToggleBtn.getAttribute("aria-expanded") === "true";
    giftPanel.hidden = expanded;
    giftToggleBtn.setAttribute("aria-expanded", String(!expanded));
    streamRoomLayout.classList.toggle("gift-panel-open", !expanded);
    streamMain.classList.toggle("gift-panel-open", !expanded);
});
window.addEventListener("pagehide", () => {
    chatStopped = true;
    clearTimeout(chatReconnectTimer);
    clearInterval(durationTimer);
    stopPresenceHeartbeat();
    chatSocket?.close();
    giftOverlayManager.destroy();
});

loadRoom()
    .then(() => {
        if (!window.LivekitClient) {
            setStatus("SDK unavailable", "error");
            showMessage(
                "Unable to load LiveKit. Check your internet connection.",
                true
            );
            connectBtn.disabled = true;
        }
    })
    .catch((error) => {
        setStatus("Unable to open room", "error");
        showMessage(error.message, true);
    });
