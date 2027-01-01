#pragma once

#include <stdint.h>

namespace selector {

enum class ButtonEvent { None, Short, Long };

class Button {
    bool raw_ = false, stable_ = false, armed_ = true, sentLong_ = false;
    uint32_t changeAt_ = 0, downAt_ = 0;
public:
    void begin(bool down, uint32_t now) {
        raw_ = stable_ = down;
        changeAt_ = downAt_ = now;
        armed_ = !down;  // ignore a key already held at boot
        sentLong_ = false;
    }

    ButtonEvent update(bool down, uint32_t now, uint32_t longMs = 0) {
        if (down != raw_) {
            raw_ = down;
            changeAt_ = now;
        }
        if (raw_ != stable_ && uint32_t(now - changeAt_) >= 35) {
            stable_ = raw_;
            if (stable_) {
                downAt_ = now;
                sentLong_ = false;
            } else {
                const bool wasArmed = armed_;
                armed_ = true;
                if (wasArmed && !sentLong_) {
                    return longMs && uint32_t(now - downAt_) >= longMs
                        ? ButtonEvent::Long : ButtonEvent::Short;
                }
            }
        }
        if (stable_ && raw_ && armed_ && !sentLong_ && longMs &&
            uint32_t(now - downAt_) >= longMs) {
            sentLong_ = true;
            return ButtonEvent::Long;
        }
        return ButtonEvent::None;
    }
};

struct Snapshot {
    int location = 0; // 0 means no server selection
    uint64_t revision = 0;
    uint64_t acknowledged = 0;
    bool ready = false;
};

struct Choice {
    int location;
    uint64_t expectedRevision;
};

class Selection {
    Snapshot current_{};
    int highlighted_ = 0;
    uint64_t tracked_ = 0;
    bool dirty_ = true, valid_ = false, uncertain_ = false, initialized_ = false;
    int wanted_ = 0;
    uint64_t base_ = 0;
    uint32_t readAt_ = 0;

public:
    int highlighted() const { return highlighted_; }
    bool fresh(uint32_t now) const { return valid_ && uint32_t(now - readAt_) <= 5000; }
    bool ready(uint32_t now) const {
        return fresh(now) && !dirty_ && !uncertain_ && highlighted_ > 0 &&
            current_.location == highlighted_ && current_.revision == tracked_ &&
            current_.ready && current_.acknowledged == tracked_;
    }
    bool needsConfirm() const { return dirty_ && !uncertain_; }
    bool awaiting() const { return uncertain_ || (!dirty_ && !current_.ready); }
    bool canConfirm(uint32_t now) const {
        return fresh(now) && highlighted_ > 0 && dirty_ && !uncertain_;
    }

    void invalidate() { valid_ = false; }

    void browse(int id) {
        if (id == highlighted_) return;
        highlighted_ = id;
        dirty_ = true;
        // An old in-flight/unknown write remains on the server if it arrived.
        // The new local highlight is never confirmed automatically.
        uncertain_ = false;
    }

    void back() {
        if (!valid_) return;
        highlighted_ = current_.location;
        tracked_ = current_.revision;
        dirty_ = highlighted_ == 0;
        uncertain_ = false;
    }

    void observe(Snapshot state, uint32_t now) {
        current_ = state;
        valid_ = true;
        readAt_ = now;
        if (!initialized_) {
            initialized_ = true;
            if (highlighted_ == 0 && state.location > 0) back();
            return;
        }
        if (uncertain_) {
            // Reconcile a lost POST response via GET, never a repeated write.
            if (state.location == wanted_ &&
                (state.revision == base_ || (state.revision > base_ && state.revision - base_ == 1))) {
                tracked_ = state.revision;
                dirty_ = false;
            } else {
                dirty_ = true;  // explicitly confirm again against this new revision
            }
            uncertain_ = false;
        } else if (!dirty_ && (state.location != highlighted_ || state.revision != tracked_)) {
            dirty_ = true; // do not quietly switch shelves after another selector changes it
        }
    }

    Choice beginConfirm(uint32_t now) {
        if (!canConfirm(now)) return {0, 0};
        wanted_ = highlighted_;
        base_ = current_.revision;
        uncertain_ = true;
        valid_ = false; // Not synced while posting
        return {wanted_, base_};
    }

    // Only use a successful, schema-valid HTTP response here. GET uses observe().
    void accepted(Snapshot state, uint32_t now) {
        if (uncertain_ && state.location == wanted_ &&
            (state.revision == base_ || (state.revision > base_ && state.revision - base_ == 1))) {
            observe(state, now);
        } else {
            invalidate(); // reconcile from an authoritative GET
        }
    }
};

} // namespace selector
