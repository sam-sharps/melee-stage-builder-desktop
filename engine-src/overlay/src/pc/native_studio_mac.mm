/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "native_chrome.h"
#include <SDL3/SDL.h>
#import <AppKit/AppKit.h>
#import <WebKit/WebKit.h>

// The game window and Metal view stay alive while WebKit covers the client area.
@interface StagePackView : NSObject <WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate>
@property(nonatomic, strong) WKWebView* browser;
@property(nonatomic, strong) NSURL* origin;
@property(nonatomic, weak) NSResponder* previousFocus;
@property(nonatomic, weak) NSWindow* host;
- (void)dismiss;
@end

@implementation StagePackView
- (BOOL)localURL:(NSURL*)url {
    return [url.scheme isEqualToString:@"http"] && [url.host isEqualToString:@"127.0.0.1"] &&
        [url.port isEqual:self.origin.port] && !url.user && !url.password;
}
- (void)dismiss {
    NSWindow* host = self.host;
    self.browser.navigationDelegate = nil;
    self.browser.UIDelegate = nil;
    [self.browser stopLoading];
    [self.browser removeFromSuperview];
    self.browser = nil;
    [host makeFirstResponder:self.previousFocus ?: host.contentView];
    self.previousFocus = nil;
    self.host = nil;
}
- (void)webView:(WKWebView*)view decidePolicyForNavigationAction:(WKNavigationAction*)action
        decisionHandler:(void (^)(WKNavigationActionPolicy))reply {
    NSURL* url = action.request.URL;
    if ([self localURL:url] && [url.path isEqualToString:@"/__stage_builder_home__"] &&
        action.targetFrame.mainFrame) {
        reply(WKNavigationActionPolicyCancel);
        [self dismiss];
        return;
    }
    if ([self localURL:url] || [url.scheme isEqualToString:@"blob"]) {
        reply(action.shouldPerformDownload ? WKNavigationActionPolicyDownload : WKNavigationActionPolicyAllow);
        return;
    }
    reply(WKNavigationActionPolicyCancel);
    if (action.navigationType == WKNavigationTypeLinkActivated && [url.scheme isEqualToString:@"https"])
        [NSWorkspace.sharedWorkspace openURL:url];
}
- (void)webView:(WKWebView*)view decidePolicyForNavigationResponse:(WKNavigationResponse*)response
        decisionHandler:(void (^)(WKNavigationResponsePolicy))reply {
    NSHTTPURLResponse* http = [response.response isKindOfClass:[NSHTTPURLResponse class]] ?
        (NSHTTPURLResponse*)response.response : nil;
    NSString* disposition = [http valueForHTTPHeaderField:@"Content-Disposition"];
    reply([disposition.lowercaseString hasPrefix:@"attachment"] || !response.canShowMIMEType ?
        WKNavigationResponsePolicyDownload : WKNavigationResponsePolicyAllow);
}
- (WKWebView*)webView:(WKWebView*)view createWebViewWithConfiguration:(WKWebViewConfiguration*)config
        forNavigationAction:(WKNavigationAction*)action windowFeatures:(WKWindowFeatures*)features {
    if (!action.targetFrame && [self localURL:action.request.URL]) [view loadRequest:action.request];
    return nil;
}
- (void)webView:(WKWebView*)view navigationAction:(WKNavigationAction*)action didBecomeDownload:(WKDownload*)download {
    download.delegate = self;
}
- (void)webView:(WKWebView*)view navigationResponse:(WKNavigationResponse*)response didBecomeDownload:(WKDownload*)download {
    download.delegate = self;
}
- (void)download:(WKDownload*)download decideDestinationUsingResponse:(NSURLResponse*)response
        suggestedFilename:(NSString*)filename completionHandler:(void (^)(NSURL*))reply {
    NSWindow* host = self.host;
    if (!host) { reply(nil); return; }
    NSSavePanel* sheet = [NSSavePanel savePanel];
    sheet.nameFieldStringValue = filename.lastPathComponent;
    [sheet beginSheetModalForWindow:host completionHandler:^(NSModalResponse result) {
        reply(result == NSModalResponseOK ? sheet.URL : nil);
    }];
}
- (void)webView:(WKWebView*)view runOpenPanelWithParameters:(WKOpenPanelParameters*)options
        initiatedByFrame:(WKFrameInfo*)frame completionHandler:(void (^)(NSArray<NSURL*>*))reply {
    NSOpenPanel* sheet = [NSOpenPanel openPanel];
    sheet.allowsMultipleSelection = options.allowsMultipleSelection;
    sheet.canChooseDirectories = options.allowsDirectories;
    [sheet beginSheetModalForWindow:self.host completionHandler:^(NSModalResponse result) {
        reply(result == NSModalResponseOK ? sheet.URLs : nil);
    }];
}
- (void)webView:(WKWebView*)view runJavaScriptAlertPanelWithMessage:(NSString*)message
        initiatedByFrame:(WKFrameInfo*)frame completionHandler:(void (^)(void))reply {
    NSAlert* alert = [NSAlert new]; alert.messageText = message;
    [alert addButtonWithTitle:@"OK"];
    [alert beginSheetModalForWindow:self.host completionHandler:^(NSModalResponse result) { reply(); }];
}
- (void)webView:(WKWebView*)view runJavaScriptConfirmPanelWithMessage:(NSString*)message
        initiatedByFrame:(WKFrameInfo*)frame completionHandler:(void (^)(BOOL))reply {
    NSAlert* alert = [NSAlert new]; alert.messageText = message;
    [alert addButtonWithTitle:@"OK"]; [alert addButtonWithTitle:@"Cancel"];
    [alert beginSheetModalForWindow:self.host completionHandler:^(NSModalResponse result) {
        reply(result == NSAlertFirstButtonReturn);
    }];
}
- (void)webView:(WKWebView*)view runJavaScriptTextInputPanelWithPrompt:(NSString*)prompt
        defaultText:(NSString*)value initiatedByFrame:(WKFrameInfo*)frame completionHandler:(void (^)(NSString*))reply {
    NSAlert* alert = [NSAlert new]; alert.messageText = prompt;
    NSTextField* field = [[NSTextField alloc] initWithFrame:NSMakeRect(0, 0, 320, 24)];
    field.stringValue = value ?: @""; alert.accessoryView = field;
    [alert addButtonWithTitle:@"OK"]; [alert addButtonWithTitle:@"Cancel"];
    [alert beginSheetModalForWindow:self.host completionHandler:^(NSModalResponse result) {
        reply(result == NSAlertFirstButtonReturn ? field.stringValue : nil);
    }];
}
@end

static StagePackView* studio;
static NSWindow* game_window(SDL_Window* window) {
    if (!window || !NSThread.isMainThread) return nil;
    return (__bridge NSWindow*)SDL_GetPointerProperty(SDL_GetWindowProperties(window),
        SDL_PROP_WINDOW_COCOA_WINDOW_POINTER, nullptr);
}
extern "C" bool pc_native_studio_show(SDL_Window* window, const char* url) {
    NSWindow* host = game_window(window);
    NSURL* target = url ? [NSURL URLWithString:[NSString stringWithUTF8String:url]] : nil;
    if (!host.contentView || ![target.scheme isEqualToString:@"http"] ||
        ![target.host isEqualToString:@"127.0.0.1"] || !target.port || target.user || target.password)
        return false;
    if (!studio) studio = [StagePackView new];
    if (!studio.browser || studio.host != host) {
        [studio dismiss];
        studio.host = host;
        studio.previousFocus = host.firstResponder;
        studio.browser = [[WKWebView alloc] initWithFrame:host.contentView.bounds];
        studio.browser.autoresizingMask = NSViewWidthSizable | NSViewHeightSizable;
        studio.browser.navigationDelegate = studio;
        studio.browser.UIDelegate = studio;
        [host.contentView addSubview:studio.browser positioned:NSWindowAbove relativeTo:nil];
        [studio.browser setAccessibilityLabel:@"Stage library and console ISO"];
    }
    studio.origin = target;
    [studio.browser loadRequest:[NSURLRequest requestWithURL:target]];
    [host makeFirstResponder:studio.browser];
    return true;
}
extern "C" bool pc_native_studio_set_suspended(SDL_Window* window, bool suspended) {
    NSWindow* host = game_window(window);
    WKWebView* browser = studio.browser;
    if (!host || !browser.superview || studio.host != host) return false;
    browser.hidden = suspended;
    [host makeFirstResponder:suspended ? (studio.previousFocus ?: host.contentView) : browser];
    return true;
}
extern "C" bool pc_native_studio_visible(SDL_Window* window) {
    return studio.browser.superview != nil && !studio.browser.hidden && studio.host == game_window(window);
}
extern "C" void pc_native_studio_hide(SDL_Window* window) {
    if (studio.host == game_window(window)) [studio dismiss];
}

extern "C" void pc_native_studio_action(PcStudioAction action) {
    WKWebView* browser = studio.browser;
    if (!browser || browser.hidden) return;
    if (action == PC_STUDIO_RESUMED) {
        [browser evaluateJavaScript:@"window.dispatchEvent(new Event('stage-builder-resumed'))" completionHandler:nil];
        return;
    }
    NSArray* names = @[@"", @"up", @"down", @"left", @"right", @"accept", @"back", @"previous", @"next"];
    if (action >= names.count || !browser.window.isKeyWindow || browser.window.attachedSheet) return;
    NSString* script = [NSString stringWithFormat:@"window.StageBuilder?.controller('%@')", names[action]];
    [browser evaluateJavaScript:script completionHandler:nil];
}
