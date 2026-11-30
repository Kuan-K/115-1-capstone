(function () {
    "use strict";

    class GiftOverlayManager {
        constructor(root, onQueueOverflow, options = {}) {
            this.slots = [
                root.querySelector('[data-gift-slot="left"]'),
                root.querySelector('[data-gift-slot="right"]')
            ];
            this.onQueueOverflow = onQueueOverflow;
            this.displayDuration = options.displayDuration || 5000;
            this.fadeDuration = options.fadeDuration || 400;
            this.maxQueueSize = options.maxQueueSize || 50;
            this.maxSeenEvents = options.maxSeenEvents || 1000;
            this.queue = [];
            this.active = [null, null];
            this.seenEvents = new Set();
            this.destroyed = false;
        }

        enqueue(gift) {
            if (
                this.destroyed
                || !gift
                || typeof gift.event_id !== "string"
                || this.seenEvents.has(gift.event_id)
            ) {
                return false;
            }

            this.seenEvents.add(gift.event_id);
            if (this.seenEvents.size > this.maxSeenEvents) {
                this.seenEvents.delete(this.seenEvents.values().next().value);
            }

            const available = this.active
                .map((item, index) => item === null ? index : -1)
                .filter((index) => index !== -1);
            if (available.length > 0) {
                const slot = available.length === 1
                    ? available[0]
                    : available[Math.floor(Math.random() * available.length)];
                this.show(gift, slot);
                return true;
            }

            if (this.queue.length >= this.maxQueueSize) {
                this.onQueueOverflow(gift);
                return false;
            }

            this.queue.push(gift);
            return true;
        }

        show(gift, slot) {
            const card = document.createElement("div");
            card.className = "gift-overlay-card";
            card.setAttribute("role", "img");
            card.setAttribute(
                "aria-label",
                `${gift.gift_name} from ${gift.sender_name}`
            );

            const icon = document.createElement("span");
            icon.className = "gift-overlay-icon";
            icon.textContent = gift.gift_icon;
            icon.setAttribute("aria-hidden", "true");

            const name = document.createElement("span");
            name.className = "gift-overlay-name";
            name.textContent = gift.gift_name;

            const sender = document.createElement("span");
            sender.className = "gift-overlay-sender";
            sender.textContent = gift.sender_name;

            card.append(icon, name, sender);
            this.slots[slot].replaceChildren(card);
            const entry = { card, displayTimer: null, fadeTimer: null };
            this.active[slot] = entry;
            entry.displayTimer = window.setTimeout(
                () => this.beginFade(slot, entry),
                this.displayDuration
            );
        }

        beginFade(slot, entry) {
            if (this.active[slot] !== entry) {
                return;
            }

            entry.card.classList.add("is-exiting");
            entry.fadeTimer = window.setTimeout(
                () => this.finish(slot, entry),
                this.fadeDuration
            );
        }

        finish(slot, entry) {
            if (this.active[slot] !== entry) {
                return;
            }

            entry.card.remove();
            this.active[slot] = null;
            if (this.queue.length > 0) {
                this.show(this.queue.shift(), slot);
            }
        }

        clear() {
            for (let slot = 0; slot < this.active.length; slot += 1) {
                const entry = this.active[slot];
                if (!entry) {
                    continue;
                }
                window.clearTimeout(entry.displayTimer);
                window.clearTimeout(entry.fadeTimer);
                entry.card.remove();
                this.active[slot] = null;
            }
            this.queue.length = 0;
            this.seenEvents.clear();
        }

        destroy() {
            this.clear();
            this.destroyed = true;
        }
    }

    window.GiftOverlayManager = GiftOverlayManager;
})();
