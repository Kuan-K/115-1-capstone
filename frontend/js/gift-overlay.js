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
            this.maxPerRegion = options.maxPerRegion || 5;
            this.maxSeenEvents = options.maxSeenEvents || 1000;
            this.queue = [];
            this.active = [[], []];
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

            const region = this.nextAvailableRegion();
            if (region !== null) {
                this.show(gift, region);
                return true;
            }

            if (this.queue.length >= this.maxQueueSize) {
                this.onQueueOverflow(gift);
                return false;
            }

            this.queue.push(gift);
            return true;
        }

        nextAvailableRegion() {
            const leastActive = Math.min(
                ...this.active.map((region) => region.length)
            );
            const available = this.active
                .map((region, index) => (
                    region.length < this.maxPerRegion
                    && region.length === leastActive
                        ? index
                        : -1
                ))
                .filter((index) => index !== -1);
            if (available.length === 0) {
                return null;
            }
            return available[Math.floor(Math.random() * available.length)];
        }

        show(gift, region) {
            const usedPositions = new Set(
                this.active[region].map((entry) => entry.position)
            );
            let position = 0;
            while (usedPositions.has(position)) {
                position += 1;
            }

            const card = document.createElement("div");
            card.className = "gift-overlay-card";
            card.setAttribute("role", "img");
            card.setAttribute(
                "aria-label",
                `Gift sent by ${gift.sender_name}`
            );

            const icon = document.createElement("span");
            icon.className = "gift-overlay-icon";
            icon.textContent = gift.gift_icon;
            icon.setAttribute("aria-hidden", "true");

            const sender = document.createElement("span");
            sender.className = "gift-overlay-sender";
            sender.textContent = gift.sender_name;
            sender.title = gift.sender_name;

            card.append(icon, sender);
            card.style.gridColumn = String((position % 2) + 1);
            card.style.gridRow = String(Math.floor(position / 2) + 1);
            this.slots[region].append(card);
            const entry = {
                card,
                position,
                displayTimer: null,
                fadeTimer: null
            };
            this.active[region].push(entry);
            entry.displayTimer = window.setTimeout(
                () => this.beginFade(region, entry),
                this.displayDuration
            );
        }

        beginFade(region, entry) {
            if (!this.active[region].includes(entry)) {
                return;
            }

            entry.card.classList.add("is-exiting");
            entry.fadeTimer = window.setTimeout(
                () => this.finish(region, entry),
                this.fadeDuration
            );
        }

        finish(region, entry) {
            const index = this.active[region].indexOf(entry);
            if (index === -1) {
                return;
            }

            entry.card.remove();
            this.active[region].splice(index, 1);
            this.pump();
        }

        pump() {
            while (this.queue.length > 0) {
                const region = this.nextAvailableRegion();
                if (region === null) {
                    return;
                }
                this.show(this.queue.shift(), region);
            }
        }

        clear() {
            for (const region of this.active) {
                for (const entry of region) {
                    window.clearTimeout(entry.displayTimer);
                    window.clearTimeout(entry.fadeTimer);
                    entry.card.remove();
                }
                region.length = 0;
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
