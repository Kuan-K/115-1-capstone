
let currentUser = null;

const accountArea = document.getElementById("accountArea");
const startStreamBtn = document.getElementById("startStreamBtn");
const createRoomForm = document.getElementById("createRoomForm");
const roomTitle = document.getElementById("roomTitle");
const roomDescription = document.getElementById("roomDescription");
const roomFeedback = document.getElementById("roomFeedback");
const roomList = document.getElementById("roomList");
const roomsMessage = document.getElementById("roomsMessage");
const liveRooms = document.getElementById("liveRooms");
const refreshRoomsBtn = document.getElementById("refreshRoomsBtn");

// Create an anchor element
function createLink(text, href, className) {
    const link = document.createElement("a");
    link.textContent = text;
    link.href = href;
    link.className = className;
    return link;
}

// ========== Guest Header ==========

function showGuestHeader() {
    window.WalletHeader.unmount();
    const loginLink = createLink(
        "Login", "/login", "nav-link"
    );

    const registerLink = createLink(
        "Register", "/register", "btn btn-small"
    );

    accountArea.replaceChildren(loginLink, registerLink);
}

// ========== Logged-in Header ==========

function showUserHeader(user) {
    window.WalletHeader.mount(accountArea, user, () => {
        currentUser = null;
        showGuestHeader();
    });
}

// ========== Check Login ==========

async function checkLogin() {
    try {
        const response = await fetch("/api/auth/me", {
            credentials: "same-origin",
            cache: "no-store"
        });

        if (!response.ok) {
            currentUser = null;
            showGuestHeader();
            return;
        }

        currentUser = await response.json();
        showUserHeader(currentUser);
        liveRooms.hidden = false;
        await loadLiveRooms();

    } catch (error) {
        console.error("Login status error:", error);
        currentUser = null;
        showGuestHeader();
        liveRooms.hidden = true;
    }
}

async function requestJson(path, options = {}) {
    const response = await fetch(path, {
        credentials: "same-origin",
        ...options
    });
    const data = await response.json();

    if (!response.ok) {
        throw new Error(
            typeof data.detail === "string"
                ? data.detail
                : "Request failed"
        );
    }

    return data;
}

async function loadLiveRooms() {
    roomsMessage.textContent = "Loading live streams...";
    roomList.replaceChildren();

    try {
        const rooms = await requestJson("/api/rooms");
        roomsMessage.textContent = rooms.length
            ? ""
            : "No live streams right now.";

        for (const room of rooms) {
            const card = document.createElement("article");
            card.className = "room-card";

            const hostIdentity = document.createElement("div");
            hostIdentity.className = "room-card-host";
            const avatar = document.createElement("span");
            avatar.className = "avatar room-card-avatar";
            avatar.setAttribute("aria-hidden", "true");
            window.WalletHeader.setAvatar(avatar, room.host_avatar_url);
            const title = document.createElement("h3");
            title.textContent = room.title;

            const host = document.createElement("p");
            host.textContent = `Streaming by ${room.host_username}`;
            hostIdentity.append(avatar, host);

            const description = document.createElement("p");
            description.className = "room-card-description";
            description.textContent = room.description || "No description provided.";
            description.hidden = true;

            const infoButton = document.createElement("button");
            infoButton.className = "btn btn-outline btn-small";
            infoButton.type = "button";
            infoButton.textContent = "More Info";
            infoButton.setAttribute("aria-expanded", "false");
            infoButton.addEventListener("click", () => {
                description.hidden = !description.hidden;
                infoButton.textContent = description.hidden
                    ? "More Info"
                    : "Less Info";
                infoButton.setAttribute(
                    "aria-expanded",
                    String(!description.hidden)
                );
            });

            const watchButton = document.createElement("a");
            watchButton.className = "btn btn-primary btn-small";
            watchButton.href = `/stream/${room.id}`;
            watchButton.textContent = "Watch";

            card.append(title, hostIdentity, description, infoButton, watchButton);
            roomList.append(card);
        }
    } catch (error) {
        roomsMessage.textContent = error.message;
    }
}

// ========== Backend Status ==========

async function checkBackend() {
    const status = document.getElementById("serverStatus");

    try {
        const response = await fetch("/api/status");

        if (!response.ok) {
            throw new Error("Server unavailable");
        }

        status.textContent = "Server Online";

    } catch (error) {
        status.textContent = "Server Offline";
    }
}

// ========== Registration Success ==========

const params = new URLSearchParams(window.location.search);

if (params.get("registered") === "1") {
    const message = document.getElementById("flashMessage");
    message.textContent =
        "Account created successfully! Please login.";
    message.hidden = false;

    window.history.replaceState(null, "", "/");
}

// ========== Stream room creation ==========

startStreamBtn.addEventListener("click", async () => {
    await loginCheck;
    if (!currentUser) {
        window.location.href = "/login";
        return;
    }

    createRoomForm.hidden = false;
    roomTitle.focus();
});

createRoomForm.addEventListener("submit", async (event) => {
    event.preventDefault();

    const submitButton = document.getElementById("createRoomSubmit");
    submitButton.disabled = true;
    roomFeedback.textContent = "";
    roomFeedback.classList.remove("error");

    try {
        const room = await requestJson("/api/rooms", {
            method: "POST",
            headers: {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest"
            },
            body: JSON.stringify({
                title: roomTitle.value,
                description: roomDescription.value
            })
        });
        window.location.href = `/stream/${room.id}`;
    } catch (error) {
        roomFeedback.textContent = error.message;
        roomFeedback.classList.add("error");
        submitButton.disabled = false;
    }
});

// ========== Initialize ==========

refreshRoomsBtn.addEventListener("click", loadLiveRooms);
checkBackend();
const loginCheck = checkLogin();
