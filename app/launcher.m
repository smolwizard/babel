// Babel - the app's executable.
//
// First run (or after "Repair"): shows a welcome window with a "Download & Set Up"
// button that runs setup.sh, which downloads a private Python, the speech engine and
// the model into ~/.babel/runtime. Nothing needs to be installed beforehand.
//
// After setup: loads that Python into this process and runs babel.py, so
// macOS sees one app called "Babel" (its own name, icon and permissions).
//
// Build:  clang -fobjc-arc -O2 -framework Cocoa launcher.m -o Babel

#import <Cocoa/Cocoa.h>
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

typedef int (*PyBytesMainFn)(int, char **);

static NSString *AppHome(void) {
    return [NSHomeDirectory() stringByAppendingPathComponent:@".babel"];
}

// Carry over history, settings and the downloaded model from the earlier
// "Bark Dictation" version (copied, so the old folder stays intact).
static void MigrateOldData(void) {
    NSFileManager *fm = [NSFileManager defaultManager];
    NSString *old = [NSHomeDirectory() stringByAppendingPathComponent:@".bark-dictation"];
    NSString *home = AppHome();
    if ([fm fileExistsAtPath:home] || ![fm fileExistsAtPath:old]) return;
    [fm createDirectoryAtPath:home withIntermediateDirectories:YES attributes:nil error:nil];
    for (NSString *name in @[ @"history.jsonl", @"config.json", @"model" ]) {
        NSString *src = [old stringByAppendingPathComponent:name];
        if ([fm fileExistsAtPath:src]) {
            [fm copyItemAtPath:src toPath:[home stringByAppendingPathComponent:name] error:nil];
        }
    }
}

static NSString *RuntimeDir(void) {
    return [AppHome() stringByAppendingPathComponent:@"runtime"];
}

// The app's code lives in ~/.babel/app (installed by install.sh), not inside the
// bundle, so updating Babel doesn't change the app's signature - and macOS keeps
// its Microphone and Accessibility permissions. Falls back to the bundle.
static NSString *ResourcePath(NSString *name, NSString *ext) {
    NSString *file = [[AppHome() stringByAppendingPathComponent:@"app"]
                      stringByAppendingPathComponent:[name stringByAppendingPathExtension:ext]];
    if ([[NSFileManager defaultManager] fileExistsAtPath:file]) return file;
    return [[NSBundle mainBundle] pathForResource:name ofType:ext];
}

// Runs the Python app. Returns its exit code, or sets *error if Python can't be loaded.
static int RunPython(int argc, char *argv[], NSString **error) {
    NSString *rt = RuntimeDir();
    NSString *lib = [NSString stringWithContentsOfFile:[rt stringByAppendingPathComponent:@"libpython.path"]
                                              encoding:NSUTF8StringEncoding
                                                 error:nil];
    lib = [lib stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
    if (lib.length == 0) {
        *error = @"the Python runtime is missing";
        return -1;
    }
    NSString *script = ResourcePath(@"babel", @"py");
    if (script == nil) {
        *error = @"the app is incomplete (babel.py missing)";
        return -1;
    }
    void *handle = dlopen(lib.fileSystemRepresentation, RTLD_NOW | RTLD_GLOBAL);
    if (handle == NULL) {
        *error = [NSString stringWithFormat:@"Python couldn't be loaded (%s)", dlerror()];
        return -1;
    }
    PyBytesMainFn pymain = (PyBytesMainFn)dlsym(handle, "Py_BytesMain");
    if (pymain == NULL) {
        *error = @"Python couldn't be started";
        return -1;
    }

    // argv for Python: the venv's python (so the venv is used), the script, extra args.
    NSString *python = [rt stringByAppendingPathComponent:@"venv/bin/python"];
    char **args = calloc((size_t)argc + 2, sizeof(char *));
    if (args == NULL) {
        *error = @"out of memory";
        return -1;
    }
    int n = 0;
    args[n++] = strdup(python.fileSystemRepresentation);
    args[n++] = strdup(script.fileSystemRepresentation);
    for (int i = 1; i < argc; i++) {
        if (strncmp(argv[i], "-psn_", 5) == 0) continue;  // old LaunchServices argument
        args[n++] = argv[i];
    }
    setenv("BABEL_APP_BUNDLE", [[NSBundle mainBundle] bundlePath].fileSystemRepresentation, 1);
    return pymain(n, args);
}

static NSTextField *MakeLabel(NSString *text, CGFloat size, NSFontWeight weight, BOOL wraps) {
    NSTextField *f = wraps ? [NSTextField wrappingLabelWithString:text] : [NSTextField labelWithString:text];
    f.font = [NSFont systemFontOfSize:size weight:weight];
    return f;
}

// ---------------------------------------------------------------------------- setup window
@interface SetupController : NSObject <NSApplicationDelegate, NSWindowDelegate>
@property(strong) NSWindow *window;
@property(strong) NSTextField *statusLabel;
@property(strong) NSProgressIndicator *bar;
@property(strong) NSButton *mainButton;
@property(strong) NSButton *secondButton;
@property(strong) NSTask *task;
@property(strong) NSMutableString *pending;
@property(copy) NSString *lastError;
@property(copy) NSString *notice;
@property BOOL finished;
@property BOOL cancelled;
@property BOOL showingError;
@end

@implementation SetupController

- (void)buildMenu {
    NSMenu *main = [[NSMenu alloc] init];
    NSMenuItem *holder = [[NSMenuItem alloc] init];
    NSMenu *appMenu = [[NSMenu alloc] initWithTitle:@"Babel"];
    [appMenu addItemWithTitle:@"Quit Babel" action:@selector(terminate:) keyEquivalent:@"q"];
    holder.submenu = appMenu;
    [main addItem:holder];
    NSApp.mainMenu = main;
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
    [self buildMenu];

    CGFloat W = 540, H = 400;
    NSRect frame = NSMakeRect(0, 0, W, H);
    self.window = [[NSWindow alloc] initWithContentRect:frame
                                              styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                                         NSWindowStyleMaskFullSizeContentView)
                                                backing:NSBackingStoreBuffered
                                                  defer:NO];
    self.window.titlebarAppearsTransparent = YES;
    self.window.title = @"Babel Setup";
    self.window.titleVisibility = NSWindowTitleHidden;
    self.window.releasedWhenClosed = NO;
    self.window.delegate = self;

    NSVisualEffectView *bg = [[NSVisualEffectView alloc] initWithFrame:frame];
    bg.material = NSVisualEffectMaterialUnderWindowBackground;
    bg.blendingMode = NSVisualEffectBlendingModeBehindWindow;
    bg.state = NSVisualEffectStateFollowsWindowActiveState;
    self.window.contentView = bg;

    NSImageView *icon = [NSImageView imageViewWithImage:NSApp.applicationIconImage];
    icon.frame = NSMakeRect(40, H - 132, 84, 84);
    [bg addSubview:icon];

    NSTextField *title = MakeLabel(@"Welcome to Babel", 22, NSFontWeightBold, NO);
    title.frame = NSMakeRect(142, H - 86, W - 182, 30);
    [bg addSubview:title];

    NSTextField *body = MakeLabel(@"Hold fn, speak, and let go: your words appear wherever you're typing. "
                                  @"Everything runs privately on this Mac.",
                                  13, NSFontWeightRegular, YES);
    body.textColor = NSColor.secondaryLabelColor;
    body.frame = NSMakeRect(142, H - 140, W - 182, 50);
    [bg addSubview:body];

    NSBox *card = [[NSBox alloc] initWithFrame:NSMakeRect(40, 150, W - 80, 78)];
    card.boxType = NSBoxCustom;
    card.cornerRadius = 12;
    card.borderWidth = 0;
    card.fillColor = [NSColor.labelColor colorWithAlphaComponent:0.06];
    card.contentViewMargins = NSMakeSize(0, 0);
    [bg addSubview:card];
    NSTextField *cardTitle = MakeLabel(@"One-time setup", 13, NSFontWeightSemibold, NO);
    cardTitle.frame = NSMakeRect(16, 46, W - 112, 18);
    [card.contentView addSubview:cardTitle];
    NSTextField *cardBody = MakeLabel(@"Downloads the speech engine and model (about 1.3 GB). "
                                      @"Takes 5-15 minutes, depending on your connection.",
                                      12, NSFontWeightRegular, YES);
    cardBody.textColor = NSColor.secondaryLabelColor;
    cardBody.frame = NSMakeRect(16, 8, W - 112, 36);
    [card.contentView addSubview:cardBody];

    self.bar = [[NSProgressIndicator alloc] initWithFrame:NSMakeRect(40, 112, W - 80, 16)];
    self.bar.style = NSProgressIndicatorStyleBar;
    self.bar.indeterminate = NO;
    self.bar.minValue = 0;
    self.bar.maxValue = 100;
    self.bar.hidden = YES;
    [bg addSubview:self.bar];

    self.statusLabel = MakeLabel(self.notice ?: @"", 12, NSFontWeightRegular, YES);
    self.statusLabel.textColor = self.notice ? NSColor.systemOrangeColor : NSColor.secondaryLabelColor;
    self.statusLabel.frame = NSMakeRect(40, 70, W - 80, 34);
    [bg addSubview:self.statusLabel];

    self.mainButton = [NSButton buttonWithTitle:@"Download & Set Up" target:self action:@selector(start:)];
    self.mainButton.keyEquivalent = @"\r";
    self.mainButton.controlSize = NSControlSizeLarge;
    [self.mainButton sizeToFit];
    NSRect mb = self.mainButton.frame;
    mb.size.width = MAX(mb.size.width + 16, 170);
    mb.origin = NSMakePoint(W - 40 - mb.size.width, 24);
    self.mainButton.frame = mb;
    [bg addSubview:self.mainButton];

    self.secondButton = [NSButton buttonWithTitle:@"Quit" target:self action:@selector(second:)];
    self.secondButton.controlSize = NSControlSizeLarge;
    [self.secondButton sizeToFit];
    NSRect sb = self.secondButton.frame;
    sb.size.width = MAX(sb.size.width + 16, 110);
    sb.origin = NSMakePoint(mb.origin.x - 12 - sb.size.width, 24);
    self.secondButton.frame = sb;
    [bg addSubview:self.secondButton];

    [self.window center];
    [self.window makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)setStatus:(NSString *)text error:(BOOL)isError {
    self.statusLabel.stringValue = text ?: @"";
    self.statusLabel.textColor = isError ? NSColor.systemRedColor : NSColor.secondaryLabelColor;
}

- (void)start:(id)sender {
    if (self.task != nil || self.finished) return;
    self.lastError = nil;
    self.cancelled = NO;
    self.showingError = NO;
    self.mainButton.enabled = NO;
    self.mainButton.title = @"Setting Up…";
    self.secondButton.title = @"Cancel";
    self.bar.hidden = NO;
    self.bar.doubleValue = 1;
    [self setStatus:@"Starting…" error:NO];

    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:@"/bin/bash"];
    task.arguments = @[ ResourcePath(@"setup", @"sh") ?: @"/nonexistent" ];
    NSMutableDictionary *env = [[[NSProcessInfo processInfo] environment] mutableCopy];
    env[@"BABEL_HOME"] = AppHome();
    env[@"BABEL_APP_SCRIPT"] = ResourcePath(@"babel", @"py") ?: @"";
    task.environment = env;

    NSPipe *pipe = [NSPipe pipe];
    task.standardOutput = pipe;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];  // setup.sh writes its own log
    self.pending = [NSMutableString string];

    __weak SetupController *weakSelf = self;
    pipe.fileHandleForReading.readabilityHandler = ^(NSFileHandle *h) {
        NSData *data = h.availableData;
        if (data.length == 0) {
            h.readabilityHandler = nil;
            return;
        }
        NSString *chunk = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
        dispatch_async(dispatch_get_main_queue(), ^{
            [weakSelf consume:chunk];
        });
    };
    task.terminationHandler = ^(NSTask *t) {
        int code = t.terminationStatus;
        // let the last progress lines arrive first
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(0.3 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [weakSelf taskEnded:code];
        });
    };

    NSError *err = nil;
    if (![task launchAndReturnError:&err]) {
        [self showError:[NSString stringWithFormat:@"Setup couldn't start: %@", err.localizedDescription]];
        return;
    }
    self.task = task;
}

// Progress lines from setup.sh look like "@@ 42 Downloading…" or "@@ ERR message".
- (void)consume:(NSString *)chunk {
    [self.pending appendString:chunk];
    NSRange r;
    while ((r = [self.pending rangeOfString:@"\n"]).location != NSNotFound) {
        NSString *line = [self.pending substringToIndex:r.location];
        [self.pending deleteCharactersInRange:NSMakeRange(0, r.location + 1)];
        if (![line hasPrefix:@"@@ "]) continue;
        NSString *rest = [line substringFromIndex:3];
        NSRange sp = [rest rangeOfString:@" "];
        NSString *head = sp.location == NSNotFound ? rest : [rest substringToIndex:sp.location];
        NSString *msg = sp.location == NSNotFound ? @"" : [rest substringFromIndex:sp.location + 1];
        if ([head isEqualToString:@"ERR"]) {
            self.lastError = msg;
        } else {
            self.bar.doubleValue = head.doubleValue;
            [self setStatus:msg error:NO];
        }
    }
}

- (void)taskEnded:(int)code {
    self.task = nil;
    if (code == 0) {
        self.finished = YES;
        self.bar.doubleValue = 100;
        [self setStatus:@"All set! Starting Babel…" error:NO];
        self.mainButton.title = @"Done";
        self.secondButton.hidden = YES;
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(1.2 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
            [self relaunch];
        });
    } else if (self.cancelled) {
        self.bar.hidden = YES;
        self.mainButton.enabled = YES;
        self.mainButton.title = @"Download & Set Up";
        self.secondButton.title = @"Quit";
        [self setStatus:@"Setup was cancelled. You can start it again any time." error:NO];
    } else {
        [self showError:self.lastError ?: @"Setup stopped unexpectedly."];
    }
}

- (void)showError:(NSString *)message {
    self.task = nil;
    self.showingError = YES;
    [self setStatus:message error:YES];
    self.mainButton.enabled = YES;
    self.mainButton.title = @"Try Again";
    self.secondButton.title = @"Show Log";
}

- (void)second:(id)sender {
    if (self.task != nil) {
        self.cancelled = YES;
        [self.task terminate];
        return;
    }
    if (self.showingError) {
        NSString *log = [AppHome() stringByAppendingPathComponent:@"setup.log"];
        [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:log]];
        return;
    }
    [NSApp terminate:nil];
}

- (void)relaunch {
    // Start a fresh copy of the app (which now finds the runtime) and quit this one.
    NSTask *open = [[NSTask alloc] init];
    open.executableURL = [NSURL fileURLWithPath:@"/usr/bin/open"];
    open.arguments = @[ @"-n", [[NSBundle mainBundle] bundlePath] ];
    [open launchAndReturnError:nil];
    [NSApp terminate:nil];
}

- (void)windowWillClose:(NSNotification *)note {
    if (self.task != nil) {
        self.cancelled = YES;
        [self.task terminate];
    }
    [NSApp terminate:nil];
}

- (BOOL)applicationShouldTerminateAfterLastWindowClosed:(NSApplication *)app {
    return YES;
}

@end

// ---------------------------------------------------------------------------- entry
int main(int argc, char *argv[]) {
    @autoreleasepool {
        MigrateOldData();
        BOOL forceSetup = NO;
        for (int i = 1; i < argc; i++) {
            if (strcmp(argv[i], "--setup") == 0) forceSetup = YES;
        }
        NSString *ready = [RuntimeDir() stringByAppendingPathComponent:@"READY"];
        NSString *notice = nil;

        if (!forceSetup && [[NSFileManager defaultManager] fileExistsAtPath:ready]) {
            NSString *error = nil;
            int code = RunPython(argc, argv, &error);
            if (error == nil) return code;
            notice = [NSString stringWithFormat:@"Babel needs to be set up again: %@.", error];
            [[NSFileManager defaultManager] removeItemAtPath:ready error:nil];
        }

        NSApplication *app = [NSApplication sharedApplication];
        SetupController *controller = [[SetupController alloc] init];
        controller.notice = notice;
        app.delegate = controller;
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        [app run];
        (void)controller;
    }
    return 0;
}
