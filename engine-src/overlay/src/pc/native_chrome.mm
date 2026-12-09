/* SPDX-License-Identifier: GPL-3.0-or-later */
#include "native_chrome.h"
#include <SDL3/SDL.h>
#import <AppKit/AppKit.h>
#include <atomic>

namespace {
std::atomic<unsigned> pending{0};
std::atomic<bool> tracking{false};
void (*tracking_callback)(bool) = nullptr;
PcNativeChromeState state{};
void track(bool value) {
    if (tracking.exchange(value) != value && tracking_callback) tracking_callback(value);
}
}

/* NSWindow already belongs to SDL. Forward every existing delegate behavior,
 * including SDL's window listener class queries, and override only the native
 * fullscreen presentation policy. Replacing SDL's behavior outright breaks
 * its focus, resize, fullscreen and mouse-drag lifecycle. */
@interface MeleeNativeChrome : NSObject <NSToolbarDelegate, NSMenuDelegate, NSWindowDelegate, NSMenuItemValidation, NSToolbarItemValidation>
@property(nonatomic, weak) NSWindow* window;
@property(nonatomic, strong) id originalDelegate;
@property(nonatomic, strong) NSToolbar* originalToolbar;
@property(nonatomic, strong) NSToolbar* toolbar;
@property(nonatomic, strong) NSMenuItem* gameRoot;
@property(nonatomic, strong) NSMenuItem* diagnosticsRoot;
@property(nonatomic, strong) NSMutableArray<NSMenuItem*>* actionItems;
@property(nonatomic, strong) NSMutableSet<NSMenu*>* trackingMenus;
@property(nonatomic) NSWindowToolbarStyle originalToolbarStyle;
@property(nonatomic) BOOL fullscreenPolicyApplied;
@property(nonatomic) BOOL changedPresentationOptions;
@property(nonatomic) NSApplicationPresentationOptions originalPresentationOptions;
@property(nonatomic) NSApplicationPresentationOptions appliedPresentationOptions;
@end

@implementation MeleeNativeChrome
- (BOOL)respondsToSelector:(SEL)selector {
    return [super respondsToSelector:selector] || [self.originalDelegate respondsToSelector:selector];
}
- (BOOL)isKindOfClass:(Class)classObject {
    return [super isKindOfClass:classObject] || [self.originalDelegate isKindOfClass:classObject];
}
- (id)forwardingTargetForSelector:(SEL)selector {
    if ([self.originalDelegate respondsToSelector:selector]) return self.originalDelegate;
    return [super forwardingTargetForSelector:selector];
}
- (NSApplicationPresentationOptions)window:(NSWindow*)window
        willUseFullScreenPresentationOptions:(NSApplicationPresentationOptions)options {
    if ([self.originalDelegate respondsToSelector:_cmd])
        options = [self.originalDelegate window:window willUseFullScreenPresentationOptions:options];
    // AppKit detaches the native toolbar and reveals it with the menu bar at
    // the top edge. The gameplay surface receives no persistent toolbar inset.
    options &= ~NSApplicationPresentationHideMenuBar;
    return options | NSApplicationPresentationFullScreen |
        NSApplicationPresentationAutoHideMenuBar | NSApplicationPresentationAutoHideToolbar;
}
- (void)updateFullscreenPolicy {
    if (!state.fullscreen) {
        self.fullscreenPolicyApplied = NO;
        self.changedPresentationOptions = NO;
        return;
    }
    // SDL may create an already-fullscreen window before this bridge exists.
    // In that case no new fullscreen delegate callback will arrive. Complete
    // its native toolbar policy once the transition has made this window key.
    if (self.fullscreenPolicyApplied || NSApp.keyWindow != self.window ||
        !(self.window.styleMask & NSWindowStyleMaskFullScreen)) return;
    const auto original = NSApp.presentationOptions;
    const auto options = [self window:self.window willUseFullScreenPresentationOptions:original];
    if (options != original) {
        self.originalPresentationOptions = original;
        self.appliedPresentationOptions = options;
        self.changedPresentationOptions = YES;
        NSApp.presentationOptions = options;
    }
    self.fullscreenPolicyApplied = YES;
}
- (void)act:(id)sender {
    const unsigned action = unsigned([sender tag]);
    if (action) pending.fetch_or(action);
}
- (NSMenuItem*)item:(NSString*)title action:(unsigned)action {
    NSMenuItem* item = [[NSMenuItem alloc] initWithTitle:title action:@selector(act:) keyEquivalent:@""];
    item.target = self; item.tag = action;
    [self.actionItems addObject:item];
    return item;
}
- (NSMenu*)diagnosticMenu {
    NSMenu* menu = [[NSMenu alloc] initWithTitle:@"Diagnostics"];
    menu.delegate = self;
    [menu addItem:[self item:@"Match report…" action:PC_NATIVE_DETAILS]];
    [menu addItem:NSMenuItem.separatorItem];
    [menu addItem:[self item:@"Connection quality" action:PC_NATIVE_QUALITY]];
    [menu addItem:[self item:@"Compact counters" action:PC_NATIVE_COMPACT]];
    [menu addItem:[self item:@"Internet check" action:PC_NATIVE_INTERNET]];
    return menu;
}
- (void)menuWillOpen:(NSMenu*)menu {
    [self.trackingMenus addObject:menu]; track(true);
}
- (void)menuDidClose:(NSMenu*)menu {
    [self.trackingMenus removeObject:menu];
    if (!self.trackingMenus.count) track(false);
}
- (void)menuTrackingStarted:(NSNotification*)note {
    // Include the pre-existing application and Window menus without replacing
    // their delegates. Delegate + notification delivery is deduplicated.
    if ([note.object isKindOfClass:NSMenu.class]) [self menuWillOpen:note.object];
}
- (void)menuTrackingEnded:(NSNotification*)note {
    if ([note.object isKindOfClass:NSMenu.class]) [self menuDidClose:note.object];
}
- (BOOL)validateMenuItem:(NSMenuItem*)item {
    const unsigned action = unsigned(item.tag);
    if (action == PC_NATIVE_QUALITY) item.state = state.quality_visible ? NSControlStateValueOn : NSControlStateValueOff;
    if (action == PC_NATIVE_COMPACT) item.state = state.compact_visible ? NSControlStateValueOn : NSControlStateValueOff;
    if (action == PC_NATIVE_INTERNET) item.state = state.internet_enabled ? NSControlStateValueOn : NSControlStateValueOff;
    if (action == PC_NATIVE_STOP) item.title = state.studio_preview ? @"Return to Stage Editor" : @"Back to Home";
    if (action == PC_NATIVE_FULLSCREEN) item.title = state.fullscreen ? @"Exit Full Screen" : @"Enter Full Screen";
    if (action == PC_NATIVE_EDIT_PLAY || action == PC_NATIVE_STAGE_CONTROLS || action == PC_NATIVE_STAGE_FIGHTER) return state.live_editor;
    return state.game_active || action == PC_NATIVE_FULLSCREEN || action == PC_NATIVE_INTERNET;
}
- (BOOL)validateToolbarItem:(NSToolbarItem*)item {
    if (item.tag == PC_NATIVE_STOP) {
        item.label = state.studio_preview ? @"Return to Stage Editor" : @"Back to Home";
        item.paletteLabel = item.label;
        item.toolTip = state.studio_preview ? @"End the test and return to this stage" : @"End this game and return to Home";
        item.image.accessibilityDescription = item.label;
    }
    if (item.tag == PC_NATIVE_EDIT_PLAY || item.tag == PC_NATIVE_STAGE_CONTROLS) return state.live_editor;
    return state.game_active || item.tag == PC_NATIVE_FULLSCREEN;
}
- (NSArray<NSToolbarItemIdentifier>*)toolbarAllowedItemIdentifiers:(NSToolbar*)toolbar {
    (void)toolbar;
    return @[@"melee.settings", @"melee.diagnostics", @"melee.editPlay", @"melee.stageControls", @"melee.fullscreen", NSToolbarFlexibleSpaceItemIdentifier, @"melee.stop"];
}
- (NSArray<NSToolbarItemIdentifier>*)toolbarDefaultItemIdentifiers:(NSToolbar*)toolbar {
    return [self toolbarAllowedItemIdentifiers:toolbar];
}
- (NSToolbarItem*)toolbar:(NSToolbar*)toolbar itemForItemIdentifier:(NSToolbarItemIdentifier)identifier
        willBeInsertedIntoToolbar:(BOOL)flag {
    (void)toolbar; (void)flag;
    NSToolbarItem* item;
    if ([identifier isEqualToString:@"melee.diagnostics"]) {
        NSMenuToolbarItem* dropdown = [[NSMenuToolbarItem alloc] initWithItemIdentifier:identifier];
        dropdown.menu = [self diagnosticMenu]; dropdown.showsIndicator = YES;
        dropdown.label = @"Diagnostics"; dropdown.paletteLabel = @"Diagnostics";
        dropdown.image = [NSImage imageWithSystemSymbolName:@"waveform.path.ecg" accessibilityDescription:@"Diagnostics"];
        return dropdown;
    }
    item = [[NSToolbarItem alloc] initWithItemIdentifier:identifier];
    NSString* symbol;
    if ([identifier isEqualToString:@"melee.settings"]) {
        item.label = @"Settings"; item.tag = PC_NATIVE_SETTINGS; symbol = @"slider.horizontal.3";
        item.toolTip = @"Settings (F1)";
    } else if ([identifier isEqualToString:@"melee.stageControls"]) {
        item.label = @"Stage Controls"; item.tag = PC_NATIVE_STAGE_CONTROLS; symbol = @"questionmark.circle";
        item.toolTip = @"Show stage controls (F3)";
    } else if ([identifier isEqualToString:@"melee.editPlay"]) {
        item.label = @"Edit / Play"; item.tag = PC_NATIVE_EDIT_PLAY; symbol = @"pencil.and.outline";
        item.toolTip = @"Switch between editing and playing (F2)";
    } else if ([identifier isEqualToString:@"melee.fullscreen"]) {
        item.label = @"Full Screen"; item.tag = PC_NATIVE_FULLSCREEN; symbol = @"arrow.up.left.and.arrow.down.right";
        item.toolTip = @"Toggle full screen (Command-Enter)";
    } else if ([identifier isEqualToString:@"melee.stop"]) {
        item.label = @"Back to Home"; item.tag = PC_NATIVE_STOP; symbol = @"stop.circle";
        item.toolTip = @"End this game and return to Home";
    } else return nil;
    item.paletteLabel = item.label;
    item.image = [NSImage imageWithSystemSymbolName:symbol accessibilityDescription:item.label];
    item.target = self; item.action = @selector(act:);
    return item;
}
@end

namespace {
MeleeNativeChrome* chrome;
}
extern "C" bool pc_native_chrome_init(SDL_Window* window) {
    if (![NSThread isMainThread] || !window) return false;
    if (chrome) return chrome.window != nil;
    NSWindow* native = (__bridge NSWindow*)SDL_GetPointerProperty(SDL_GetWindowProperties(window),
        SDL_PROP_WINDOW_COCOA_WINDOW_POINTER, nullptr);
    if (!native) return false;
    @autoreleasepool {
        chrome = [MeleeNativeChrome new]; chrome.window = native;
        chrome.originalDelegate = native.delegate;
        chrome.originalToolbar = native.toolbar;
        chrome.originalToolbarStyle = native.toolbarStyle;
        chrome.actionItems = [NSMutableArray new];
        chrome.trackingMenus = [NSMutableSet new];
        [NSNotificationCenter.defaultCenter addObserver:chrome selector:@selector(menuTrackingStarted:)
            name:NSMenuDidBeginTrackingNotification object:nil];
        [NSNotificationCenter.defaultCenter addObserver:chrome selector:@selector(menuTrackingEnded:)
            name:NSMenuDidEndTrackingNotification object:nil];
        native.delegate = chrome;
        NSToolbar* toolbar = [[NSToolbar alloc] initWithIdentifier:@"NativeMelee.Toolbar"];
        toolbar.delegate = chrome; toolbar.allowsUserCustomization = NO;
        toolbar.autosavesConfiguration = NO; toolbar.displayMode = NSToolbarDisplayModeIconOnly;
        chrome.toolbar = toolbar;
        native.toolbarStyle = NSWindowToolbarStyleUnifiedCompact;
        native.toolbar = toolbar; toolbar.visible = YES;
        NSMenu* main = NSApp.mainMenu;
        if (!main) { main = [[NSMenu alloc] initWithTitle:@""]; NSApp.mainMenu = main; }
        NSMenu* game = [[NSMenu alloc] initWithTitle:@"Game"]; game.delegate = chrome;
        [game addItem:[chrome item:@"Settings…" action:PC_NATIVE_SETTINGS]];
        [game addItem:[chrome item:@"Switch Edit / Play (F2)" action:PC_NATIVE_EDIT_PLAY]];
        [game addItem:[chrome item:@"Stage Controls (F3)" action:PC_NATIVE_STAGE_CONTROLS]];
        [game addItem:[chrome item:@"Take Stage Photo (F4) — Saves Editor Changes" action:PC_NATIVE_STAGE_PHOTO]];
        [game addItem:[chrome item:@"Save and Change Test Fighter… (F5)" action:PC_NATIVE_STAGE_FIGHTER]];
        [game addItem:[chrome item:@"Enter Full Screen" action:PC_NATIVE_FULLSCREEN]];
        [game addItem:NSMenuItem.separatorItem];
        [game addItem:[chrome item:@"Back to Home" action:PC_NATIVE_STOP]];
        chrome.gameRoot = [[NSMenuItem alloc] initWithTitle:@"Game" action:nil keyEquivalent:@""];
        chrome.gameRoot.submenu = game; [main addItem:chrome.gameRoot];
        chrome.diagnosticsRoot = [[NSMenuItem alloc] initWithTitle:@"Diagnostics" action:nil keyEquivalent:@""];
        chrome.diagnosticsRoot.submenu = [chrome diagnosticMenu]; [main addItem:chrome.diagnosticsRoot];
    }
    return true;
}
extern "C" void pc_native_chrome_update(const PcNativeChromeState* next) {
    if (!next || !chrome || ![NSThread isMainThread]) return;
    const bool changed = state.game_active != next->game_active || state.fullscreen != next->fullscreen ||
        state.quality_visible != next->quality_visible || state.compact_visible != next->compact_visible ||
        state.internet_enabled != next->internet_enabled || state.live_editor != next->live_editor ||
        state.studio_preview != next->studio_preview;
    if (state.game_active != next->game_active) {
        chrome.gameRoot.hidden = !next->game_active;
        chrome.diagnosticsRoot.hidden = !next->game_active;
        chrome.window.toolbar = next->game_active ? chrome.toolbar : chrome.originalToolbar;
        chrome.window.toolbarStyle = next->game_active ? NSWindowToolbarStyleUnifiedCompact : chrome.originalToolbarStyle;
    }
    state = *next;
    [chrome updateFullscreenPolicy];
    if (!changed) return;
    for (NSMenuItem* item in chrome.actionItems) {
        item.enabled = [chrome validateMenuItem:item];
    }
    [chrome.toolbar validateVisibleItems];
}
extern "C" unsigned pc_native_chrome_take_actions(void) { return pending.exchange(0); }
extern "C" bool pc_native_chrome_tracking(void) { return tracking.load(); }
extern "C" void pc_native_chrome_set_tracking_callback(void (*callback)(bool)) { tracking_callback = callback; }
extern "C" void pc_native_chrome_shutdown(void) {
    if (!chrome || ![NSThread isMainThread]) return;
    @autoreleasepool {
        [NSNotificationCenter.defaultCenter removeObserver:chrome];
        track(false);
        NSWindow* native = chrome.window;
        if (chrome.changedPresentationOptions && NSApp.keyWindow == native &&
            (native.styleMask & NSWindowStyleMaskFullScreen) &&
            NSApp.presentationOptions == chrome.appliedPresentationOptions)
            NSApp.presentationOptions = chrome.originalPresentationOptions;
        if (native.delegate == chrome) native.delegate = chrome.originalDelegate;
        if (native.toolbar == chrome.toolbar) {
            native.toolbar = chrome.originalToolbar;
            native.toolbarStyle = chrome.originalToolbarStyle;
        }
        if (chrome.gameRoot.menu) [chrome.gameRoot.menu removeItem:chrome.gameRoot];
        if (chrome.diagnosticsRoot.menu) [chrome.diagnosticsRoot.menu removeItem:chrome.diagnosticsRoot];
        chrome.toolbar.delegate = nil;
        chrome = nil; pending.store(0); tracking_callback = nullptr; state = {};
    }
}
