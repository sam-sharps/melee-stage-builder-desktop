#import <AppKit/AppKit.h>
#import <WebKit/WebKit.h>
#include <SDL3/SDL.h>
#include <cassert>
#include "native_chrome.h"

static void pump() {
    [[NSRunLoop currentRunLoop] runUntilDate:[NSDate dateWithTimeIntervalSinceNow:0.02]];
}

static bool evaluate(WKWebView* browser, NSString* expression) {
    __block bool done = false;
    __block bool result = false;
    [browser evaluateJavaScript:expression completionHandler:^(id value, NSError* error) {
        result = !error && [value isEqual:@YES];
        done = true;
    }];
    NSDate* limit = [NSDate dateWithTimeIntervalSinceNow:5];
    while (!done && limit.timeIntervalSinceNow > 0) pump();
    return done && result;
}

int main(int argc, char** argv) {
    @autoreleasepool {
        assert(argc == 2);
        [NSApplication sharedApplication];
        [NSApp setActivationPolicy:NSApplicationActivationPolicyAccessory];
        if (!SDL_Init(SDL_INIT_VIDEO)) return 77;
        SDL_Window* window = SDL_CreateWindow("Studio test", 640, 480, SDL_WINDOW_HIDDEN);
        if (!window) return 77;
        NSWindow* host = (__bridge NSWindow*)SDL_GetPointerProperty(
            SDL_GetWindowProperties(window), SDL_PROP_WINDOW_COCOA_WINDOW_POINTER, nullptr);
        assert(pc_native_studio_show(window, argv[1]));
        WKWebView* browser = nil;
        for (NSView* view in host.contentView.subviews) {
            if ([view isKindOfClass:WKWebView.class]) browser = (WKWebView*)view;
        }
        assert(browser && browser.window == host);
        NSDate* limit = [NSDate dateWithTimeIntervalSinceNow:15];
        while (!evaluate(browser, @"!!document.querySelector('input')")) {
            assert(limit.timeIntervalSinceNow > 0);
            pump();
        }
        // A navigation can restore a field from history. This object only lives
        // in the original JavaScript context, just like the editor's undo stack.
        assert(evaluate(browser, @"window.edits = [document.querySelector('input')];"
                                   "edits[0].value = 'platform'; true"));
        assert(evaluate(browser, @"window.resumes = 0; window.addEventListener('stage-builder-resumed', "
                                   "() => ++window.resumes); true"));
        for (int cycle = 0; cycle < 2; ++cycle) {
            assert(pc_native_studio_set_suspended(window, true));
            assert(browser.hidden && !pc_native_studio_visible(window));
            pc_native_studio_action(PC_STUDIO_RESUMED); // Hidden pages cannot accept edits yet.
            assert(pc_native_studio_set_suspended(window, false));
            assert(browser.window == host && pc_native_studio_visible(window));
            pc_native_studio_action(PC_STUDIO_RESUMED);
            assert(evaluate(browser, [NSString stringWithFormat:@"window.resumes === %d", cycle + 1]));
            assert(evaluate(browser, @"edits[0] === document.querySelector('input')"
                                       " && edits[0].value === 'platform'"));
        }
        pc_native_studio_hide(window);
        assert(!browser.superview && !pc_native_studio_visible(window));
        assert(!pc_native_studio_set_suspended(window, false));
        SDL_DestroyWindow(window);
        SDL_Quit();
    }
}
