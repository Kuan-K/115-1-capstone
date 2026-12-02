const accountArea = document.getElementById("accountArea");
const profileForm = document.getElementById("profileForm");
const profileUsername = document.getElementById("profileUsername");
const subscriptionPrice = document.getElementById("subscriptionPrice");
const profileFeedback = document.getElementById("profileFeedback");
const saveProfileBtn = document.getElementById("saveProfileBtn");
const avatarUploadForm = document.getElementById("avatarUploadForm");
const avatarFile = document.getElementById("avatarFile");
const avatarFeedback = document.getElementById("avatarFeedback");
const uploadAvatarBtn = document.getElementById("uploadAvatarBtn");
const profileAvatar = document.getElementById("profileAvatar");

let currentUser = null;

async function requestJson(path, options = {}) {
    const response = await fetch(path, {
        credentials: "same-origin",
        cache: "no-store",
        ...options
    });
    const data = await response.json();
    if (!response.ok) {
        if (response.status === 401) {
            window.location.replace(
                `/login?next=${encodeURIComponent("/profile")}`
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

function updateAvatar(avatarUrl) {
    window.WalletHeader.setAvatar(profileAvatar, avatarUrl);
    const headerAvatar = accountArea.querySelector(".avatar");
    if (headerAvatar) {
        window.WalletHeader.setAvatar(headerAvatar, avatarUrl);
    }
    currentUser.avatar_url = avatarUrl;
}

profileForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    saveProfileBtn.disabled = true;
    profileFeedback.textContent = "";
    profileFeedback.classList.remove("error");
    try {
        const profile = await requestJson("/api/profile", {
            method: "PATCH",
            headers: {
                "Content-Type": "application/json",
                "X-Requested-With": "XMLHttpRequest"
            },
            body: JSON.stringify({
                username: profileUsername.value,
                subscription_price: Number(subscriptionPrice.value)
            })
        });
        currentUser.username = profile.username;
        currentUser.subscription_price = profile.subscription_price;
        profileUsername.value = profile.username;
        subscriptionPrice.value = String(profile.subscription_price);
        const headerUsername = accountArea.querySelector(".username");
        if (headerUsername) {
            headerUsername.textContent = profile.username;
        }
        profileFeedback.textContent = "Profile settings saved.";
    } catch (error) {
        profileFeedback.textContent = error.message;
        profileFeedback.classList.add("error");
    } finally {
        saveProfileBtn.disabled = false;
    }
});

avatarUploadForm.addEventListener("submit", async (event) => {
    event.preventDefault();
    const image = avatarFile.files[0];
    if (!image) {
        avatarFeedback.textContent = "Choose an image to upload.";
        avatarFeedback.classList.add("error");
        return;
    }
    if (image.size > 2 * 1024 * 1024) {
        avatarFeedback.textContent = "Avatar images must be 2 MB or smaller.";
        avatarFeedback.classList.add("error");
        return;
    }

    uploadAvatarBtn.disabled = true;
    avatarFeedback.textContent = "";
    avatarFeedback.classList.remove("error");
    try {
        const formData = new FormData();
        formData.append("image", image);
        const result = await requestJson("/api/profile/avatar", {
            method: "POST",
            headers: {
                "X-Requested-With": "XMLHttpRequest"
            },
            body: formData
        });
        updateAvatar(result.avatar_url);
        avatarFile.value = "";
        avatarFeedback.textContent = "Avatar updated.";
    } catch (error) {
        avatarFeedback.textContent = error.message;
        avatarFeedback.classList.add("error");
    } finally {
        uploadAvatarBtn.disabled = false;
    }
});

async function loadProfile() {
    currentUser = await requestJson("/api/auth/me");
    window.WalletHeader.mount(accountArea, currentUser, () => {
        window.location.replace("/");
    });
    const profile = await requestJson("/api/profile");
    profileUsername.value = profile.username;
    subscriptionPrice.value = String(profile.subscription_price);
    updateAvatar(profile.avatar_url);
}

loadProfile().catch((error) => {
    profileFeedback.textContent = error.message;
    profileFeedback.classList.add("error");
});
