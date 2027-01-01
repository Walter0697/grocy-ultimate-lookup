#include <cassert>
#include <cstdint>
#include <iostream>
#include "selector_logic.h"

using namespace selector;

static void debouncing() {
    Button b;
    b.begin(false, 0);
    assert(b.update(true, 10) == ButtonEvent::None);
    assert(b.update(false, 15) == ButtonEvent::None);
    assert(b.update(true, 20) == ButtonEvent::None);
    assert(b.update(true, 55) == ButtonEvent::None);
    assert(b.update(false, 80) == ButtonEvent::None);
    assert(b.update(true, 85) == ButtonEvent::None);
    assert(b.update(false, 90) == ButtonEvent::None);
    assert(b.update(false, 125) == ButtonEvent::Short);
    assert(b.update(false, 1000) == ButtonEvent::None);

    Button ok;
    ok.begin(false, 0);
    ok.update(true, 10, 700);
    ok.update(true, 45, 700);
    assert(ok.update(true, 744, 700) == ButtonEvent::None);
    assert(ok.update(true, 745, 700) == ButtonEvent::Long);
    assert(ok.update(true, 1000, 700) == ButtonEvent::None);
    ok.update(false, 1010, 700);
    assert(ok.update(false, 1045, 700) == ButtonEvent::None);
    // An already-held key at boot cannot confirm.
    ok.begin(true, 2000);
    assert(ok.update(true, 3000, 700) == ButtonEvent::None);
    ok.update(false, 3010, 700);
    assert(ok.update(false, 3045, 700) == ButtonEvent::None);
}

static void selection_flow() {
    Selection s;
    s.observe({3, 1, 1, true}, 100);
    assert(s.ready(100));
    s.browse(4);
    assert(!s.ready(101) && s.canConfirm(101));
    auto c = s.beginConfirm(102);
    assert(c.location == 4 && c.expectedRevision == 1);
    assert(!s.ready(102) && !s.canConfirm(102));
    assert(s.beginConfirm(103).location == 0); // repeated gesture cannot POST again
    s.accepted({4, 2, 0, false}, 104);
    assert(!s.ready(104) && !s.canConfirm(104) && s.awaiting());
    s.observe({4, 2, 2, true}, 200);
    assert(s.ready(200));
    assert(!s.ready(5201)); // expires without a new GET
    s.invalidate();
    assert(!s.ready(201) && !s.canConfirm(201));
    s.observe({4, 2, 2, true}, 300);
    assert(s.ready(300)); // previously accepted location remains canonical
    // External selection changes the revision, even with the same shelf name.
    s.observe({4, 3, 3, true}, 310);
    assert(!s.ready(310) && s.canConfirm(310));
    s.back();  // explicit adoption of server's latest selection
    assert(s.ready(310));
}

static void reconcile_lost_post() {
    Selection s;
    s.observe({3, 7, 7, true}, 0);
    s.browse(4);
    assert(s.beginConfirm(1).location == 4);
    s.invalidate(); // lost response; POST could have reached server.
    assert(!s.canConfirm(2) && !s.ready(2));
    s.observe({4, 8, 0, false}, 3);
    assert(!s.ready(3) && !s.canConfirm(3));
    s.observe({4, 8, 8, true}, 4);
    assert(s.ready(4));  // exact authoritative match, no duplicate POST.

    s.browse(3);
    assert(s.beginConfirm(5).location == 3);
    s.invalidate();
    s.observe({4, 8, 8, true}, 6); // POST never reached server
    assert(!s.ready(6) && s.canConfirm(6));
    assert(s.beginConfirm(7).expectedRevision == 8); // only explicit fresh attempt
    s.accepted({3, 9, 0, false}, 8);
    s.observe({3, 9, 8, true}, 9); // mismatched acknowledgement never makes Ready.
    assert(!s.ready(9));
    s.observe({3, 9, 9, true}, 10);
    assert(s.ready(10));

    s.browse(4);
    assert(s.beginConfirm(11).location == 4);
    s.invalidate();
    s.browse(5); // user changes the local highlight during unknown outcome
    s.observe({4, 10, 10, true}, 12);
    assert(s.highlighted() == 5 && !s.ready(12) && s.canConfirm(12));
}

static void unselected_and_rollover() {
    Selection s;
    s.observe({0, 0, 0, false}, UINT32_MAX - 50);
    assert(!s.ready(UINT32_MAX - 50));
    s.browse(4);
    assert(s.beginConfirm(20).location == 4); // unsigned elapsed across rollover
    s.accepted({4, 1, 1, true}, 21);
    assert(s.ready(22));
}

int main() {
    debouncing();
    selection_flow();
    reconcile_lost_post();
    unselected_and_rollover();
    std::cout << "selector logic: all assertions passed\n";
}
