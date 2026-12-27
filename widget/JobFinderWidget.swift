// Job Finder desktop widget: sits on the desktop (below normal windows) and shows
// whether the website is running, today's numbers and the top 5 jobs. Once a day (after `daily_hour`, default 7 AM)
// it runs `jobfinder.py daily` to fetch and score new jobs.
//
// Build and install with widget/install.sh.

import AppKit

// MARK: - Paths and the Python side

let home = FileManager.default.homeDirectoryForCurrentUser.path
// The repo folder has gone by both names; use whichever holds the app.
let projectDir = ProcessInfo.processInfo.environment["JOB_FINDER_DIR"]
    ?? ["Projects_Repo", "Projects"].map { "\(home)/Desktop/Dev/\($0)/job-finder" }
        .first { FileManager.default.fileExists(atPath: "\($0)/jobfinder.py") }
    ?? "\(home)/Desktop/Dev/Projects_Repo/job-finder"
let dailyLog = "\(projectDir)/data/daily.log"
let pythonPath: String = {
    for p in ["\(home)/.local/bin/python3", "/opt/homebrew/bin/python3", "/usr/local/bin/python3", "/usr/bin/python3"]
    where FileManager.default.isExecutableFile(atPath: p) {
        return p
    }
    return "/usr/bin/python3"
}()

struct TopJob: Decodable {
    let id: String
    let company: String?
    let title: String?
    let location: String?
    let url: String?
    let fit: Double?
    let track: String?
    let open_days: Double?
    let typical_days: Double?
    let closing_soon: Bool?
    let ai_score: Double?
    let reason: String?
    let near_home: Bool?
}

struct Summary: Decodable {
    let new_today: Int
    let new_today_swe: Int
    let new_today_people: Int
    let great_today: Int
    let great_score: Int
    let days_since_applied: Int?
    let applied_today: Int
    let goal: Int
    let daily_hour: Int
    let last_fetch: Double?
    let running: Bool
    let top: [TopJob]
    let near_to_review: Int?
    let near_new_today: Int?
}

/// Runs `python3 jobfinder.py <args>`. Output goes to `logPath` if given, else is returned.
@discardableResult
func runJobFinder(_ args: [String], logPath: String? = nil,
                  done: @escaping (Int32, Data, String) -> Void) -> Process {
    let p = Process()
    p.executableURL = URL(fileURLWithPath: pythonPath)
    p.arguments = ["-u", "\(projectDir)/jobfinder.py"] + args
    p.currentDirectoryURL = URL(fileURLWithPath: projectDir)
    var env = ProcessInfo.processInfo.environment
    // Apps started at login get a bare PATH; `claude` (used for scoring) lives in ~/.local/bin.
    env["PATH"] = "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
    p.environment = env
    let out = Pipe(), err = Pipe()
    if let logPath = logPath {
        if !FileManager.default.fileExists(atPath: logPath) {
            FileManager.default.createFile(atPath: logPath, contents: nil)
        }
        let fh = FileHandle(forWritingAtPath: logPath)
        fh?.truncateFile(atOffset: 0)
        p.standardOutput = fh
        p.standardError = fh
    } else {
        p.standardOutput = out
        p.standardError = err
    }
    do {
        try p.run()
    } catch {
        DispatchQueue.main.async { done(-1, Data(), "Couldn't start Python: \(error.localizedDescription)") }
        return p
    }
    DispatchQueue.global().async {
        let data = logPath == nil ? out.fileHandleForReading.readDataToEndOfFile() : Data()
        let errData = logPath == nil ? err.fileHandleForReading.readDataToEndOfFile() : Data()
        p.waitUntilExit()
        let errText = String(data: errData, encoding: .utf8) ?? ""
        DispatchQueue.main.async { done(p.terminationStatus, data, errText) }
    }
    return p
}

func openInBrowser(_ url: URL) {
    let chrome = URL(fileURLWithPath: "/Applications/Google Chrome.app")
    if FileManager.default.fileExists(atPath: chrome.path) {
        NSWorkspace.shared.open([url], withApplicationAt: chrome, configuration: NSWorkspace.OpenConfiguration())
    } else {
        NSWorkspace.shared.open(url)
    }
}
// MARK: - Look

let siteURL = URL(string: "http://127.0.0.1:8765")!

func roundedFont(_ size: CGFloat, _ weight: NSFont.Weight) -> NSFont {
    let f = NSFont.systemFont(ofSize: size, weight: weight)
    return NSFont(descriptor: f.fontDescriptor.withDesign(.rounded) ?? f.fontDescriptor, size: size) ?? f
}

func label(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular,
           color: NSColor = .labelColor) -> NSTextField {
    let l = NSTextField(labelWithString: text)
    l.font = .systemFont(ofSize: size, weight: weight)
    l.textColor = color
    l.lineBreakMode = .byTruncatingTail
    l.maximumNumberOfLines = 1
    l.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)
    return l
}

/// A rounded box whose colors follow light / dark mode.
class Fill: NSView {
    var color: NSColor { didSet { needsDisplay = true } }
    var border: NSColor? { didSet { needsDisplay = true } }

    init(_ color: NSColor, radius: CGFloat = 10, border: NSColor? = nil) {
        self.color = color
        self.border = border
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = radius
        layer?.cornerCurve = .continuous
    }
    required init?(coder: NSCoder) { fatalError() }

    override var wantsUpdateLayer: Bool { true }
    override func updateLayer() {
        layer?.backgroundColor = color.cgColor
        layer?.borderColor = border?.cgColor
        layer?.borderWidth = border == nil ? 0 : 1
    }
    override func viewDidChangeEffectiveAppearance() { needsDisplay = true }

    /// Put `content` inside with padding.
    func wrap(_ content: NSView, _ inset: NSEdgeInsets) {
        content.translatesAutoresizingMaskIntoConstraints = false
        addSubview(content)
        NSLayoutConstraint.activate([
            content.leadingAnchor.constraint(equalTo: leadingAnchor, constant: inset.left),
            content.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -inset.right),
            content.topAnchor.constraint(equalTo: topAnchor, constant: inset.top),
            content.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -inset.bottom),
        ])
    }
}

/// Borderless windows can't take focus by default; this one can, so its buttons respond.
final class WidgetWindow: NSWindow {
    override var canBecomeKey: Bool { true }
}

/// The widget's background: solid (easy to read over any wallpaper). Drag it to move.
final class Background: Fill {
    override func mouseDown(with event: NSEvent) { window?.performDrag(with: event) }
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

final class FirstClickButton: NSButton {
    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
}

/// Something clickable (a job, the near-Kirkland bar) that highlights under the mouse.
final class ClickRow: Fill {
    var onClick: (() -> Void)?
    let rest: NSColor, hover: NSColor
    private var tracking: NSTrackingArea?

    init(rest: NSColor = .clear, hover: NSColor = NSColor.labelColor.withAlphaComponent(0.07),
         radius: CGFloat = 8, border: NSColor? = nil) {
        self.rest = rest
        self.hover = hover
        super.init(rest, radius: radius, border: border)
    }
    required init?(coder: NSCoder) { fatalError() }

    override func acceptsFirstMouse(for event: NSEvent?) -> Bool { true }
    override func mouseDown(with event: NSEvent) {}
    override func mouseUp(with event: NSEvent) {
        if bounds.contains(convert(event.locationInWindow, from: nil)) { onClick?() }
    }
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = tracking { removeTrackingArea(t) }
        tracking = NSTrackingArea(rect: bounds, options: [.mouseEnteredAndExited, .activeAlways], owner: self)
        addTrackingArea(tracking!)
    }
    override func mouseEntered(with event: NSEvent) {
        color = hover
        NSCursor.pointingHand.set()
    }
    override func mouseExited(with event: NSEvent) {
        color = rest
        NSCursor.arrow.set()
    }
}

func symbolButton(_ symbol: String, tip: String, target: AnyObject, action: Selector,
                  size: CGFloat = 15, tint: NSColor = .secondaryLabelColor) -> NSButton {
    let b = FirstClickButton()
    b.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tip)?
        .withSymbolConfiguration(.init(pointSize: size, weight: .medium))
    b.imagePosition = .imageOnly
    b.isBordered = false
    b.contentTintColor = tint
    b.toolTip = tip
    b.target = target
    b.action = action
    b.setContentHuggingPriority(.required, for: .horizontal)
    return b
}

func textButton(_ title: String, target: AnyObject, action: Selector, primary: Bool = false) -> NSButton {
    let b = FirstClickButton(title: title, target: target, action: action)
    b.bezelStyle = .rounded
    b.controlSize = .regular
    b.font = .systemFont(ofSize: 12.5, weight: .semibold)
    if primary { b.keyEquivalent = "\r" }   // drawn in the accent color
    b.setContentHuggingPriority(.required, for: .horizontal)
    return b
}

func dot(_ color: NSColor) -> Fill {
    let d = Fill(color, radius: 5)
    d.translatesAutoresizingMaskIntoConstraints = false
    NSLayoutConstraint.activate([d.widthAnchor.constraint(equalToConstant: 10),
                                 d.heightAnchor.constraint(equalToConstant: 10)])
    return d
}

func hstack(_ views: [NSView], spacing: CGFloat = 8) -> NSStackView {
    let s = NSStackView(views: views)
    s.orientation = .horizontal
    s.alignment = .centerY
    s.spacing = spacing
    return s
}

func vstack(_ views: [NSView], spacing: CGFloat = 2) -> NSStackView {
    let s = NSStackView(views: views)
    s.orientation = .vertical
    s.alignment = .leading
    s.spacing = spacing
    return s
}

// MARK: - The website (jobfinder.py serve)

enum SiteState { case checking, on, off, outdated }

/// Is the website running, and is it the current version? (Old versions lack /api/ping.)
func checkSite(_ done: @escaping (SiteState) -> Void) {
    let req = URLRequest(url: URL(string: siteURL.absoluteString + "/api/ping")!, timeoutInterval: 2)
    URLSession.shared.dataTask(with: req) { _, resp, err in
        let code = (resp as? HTTPURLResponse)?.statusCode
        let state: SiteState = err != nil || code == nil ? .off : code == 404 ? .outdated : .on
        DispatchQueue.main.async { done(state) }
    }.resume()
}

func stopSite(_ done: @escaping () -> Void) {
    var req = URLRequest(url: siteURL.appendingPathComponent("api/quit"), timeoutInterval: 3)
    req.httpMethod = "POST"
    req.httpBody = Data("{}".utf8)
    URLSession.shared.dataTask(with: req) { _, _, _ in DispatchQueue.main.async { done() } }.resume()
}

// MARK: - Widget

final class Widget: NSObject, NSApplicationDelegate {
    let width: CGFloat = 404
    var inner: CGFloat { width - 32 }
    var window: WidgetWindow!
    let stack = NSStackView()
    let status = label("Loading…", size: 12, color: .secondaryLabelColor)
    var tiles: [(box: Fill, value: NSTextField, caption: NSTextField)] = []
    let rows = NSStackView()
    let nearBar = ClickRow(rest: NSColor.systemGreen.withAlphaComponent(0.14),
                           hover: NSColor.systemGreen.withAlphaComponent(0.24), radius: 10,
                           border: NSColor.systemGreen.withAlphaComponent(0.55))
    let nearText = label("", size: 13.5, weight: .semibold)
    let nearDetail = label("", size: 12, color: .secondaryLabelColor)
    let footer = label("", size: 11.5, color: .secondaryLabelColor)

    // Website bar
    let siteBox = Fill(NSColor.labelColor.withAlphaComponent(0.06), radius: 10)
    let siteDot = dot(.systemGray)
    let siteTitle = label("Website: checking…", size: 13.5, weight: .bold)
    let siteDetail = label("", size: 11.5, color: .secondaryLabelColor)
    let siteButtons = hstack([], spacing: 6)
    var site: SiteState = .checking
    var siteTimer: Timer?

    // Collapsed: just the header and one line (website on/off, near jobs, applied today).
    var collapsed = UserDefaults.standard.bool(forKey: "collapsed")
    var fullViews: [NSView] = []
    let compactRow = ClickRow(rest: NSColor.labelColor.withAlphaComponent(0.06),
                              hover: NSColor.labelColor.withAlphaComponent(0.11), radius: 10)
    let compactDot = dot(.systemGray)
    let compactText = label("", size: 12.5, weight: .semibold)
    var collapseButton: NSButton!

    var summary: Summary?
    var dailyProcess: Process?
    var loading = false
    var timer: Timer?

    func applicationDidFinishLaunching(_ note: Notification) {
        buildWindow()
        refresh()
        refreshSite()
        // Re-check every 5 minutes: picks up applies made on the website, and starts the
        // daily search once it's past the daily hour.
        timer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) { [weak self] _ in self?.refresh() }
        // The website check is cheap: keep it current.
        siteTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in self?.refreshSite() }
        // Refresh when the Mac wakes up, so the daily search starts right away if it was asleep at 7.
        NSWorkspace.shared.notificationCenter.addObserver(forName: NSWorkspace.didWakeNotification, object: nil,
                                                          queue: .main) { [weak self] _ in
            self?.refresh()
            self?.refreshSite()
        }
    }

    func add(_ v: NSView, width w: CGFloat? = nil) {
        stack.addArrangedSubview(v)
        v.widthAnchor.constraint(equalToConstant: w ?? inner).isActive = true
    }

    func sectionLabel(_ text: String) -> NSTextField {
        let l = label(text, size: 11, weight: .bold, color: .secondaryLabelColor)
        l.attributedStringValue = NSAttributedString(string: text, attributes: [
            .kern: 0.8, .font: NSFont.systemFont(ofSize: 11, weight: .bold), .foregroundColor: NSColor.secondaryLabelColor])
        return l
    }

    func buildWindow() {
        window = WidgetWindow(contentRect: NSRect(x: 0, y: 0, width: width, height: 400),
                              styleMask: [.borderless], backing: .buffered, defer: false)
        window.isOpaque = false
        window.backgroundColor = .clear
        window.hasShadow = true
        // Above the desktop icons, below every normal window.
        window.level = NSWindow.Level(rawValue: Int(CGWindowLevelForKey(.desktopIconWindow)) + 1)
        window.collectionBehavior = [.canJoinAllSpaces, .stationary, .ignoresCycle]

        let bg = Background(.windowBackgroundColor, radius: 18, border: .separatorColor)
        bg.layer?.masksToBounds = true
        bg.menu = contextMenu()
        window.contentView = bg

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 12
        stack.edgeInsets = NSEdgeInsets(top: 16, left: 16, bottom: 14, right: 16)
        stack.translatesAutoresizingMaskIntoConstraints = false
        bg.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: bg.leadingAnchor),
            stack.topAnchor.constraint(equalTo: bg.topAnchor),
            stack.widthAnchor.constraint(equalToConstant: width),
        ])

        // Header: name, when it last searched, search-now button.
        let icon = NSImageView(image: NSImage(systemSymbolName: "briefcase.fill", accessibilityDescription: nil)!
            .withSymbolConfiguration(.init(pointSize: 17, weight: .semibold))!)
        icon.contentTintColor = .controlAccentColor
        let title = label("Job Finder", size: 17, weight: .bold)
        let search = symbolButton("arrow.clockwise.circle.fill", tip: "Search for new jobs now (about 15 minutes)",
                                  target: self, action: #selector(searchNow), size: 22, tint: .controlAccentColor)
        collapseButton = symbolButton("chevron.up.circle", tip: "", target: self, action: #selector(toggleCollapsed),
                                      size: 22)
        add(hstack([icon, vstack([title, status], spacing: 0), NSView(), search, collapseButton], spacing: 10))

        // The one-line version shown when collapsed. Click it to expand.
        compactRow.toolTip = "Click to show everything"
        compactRow.onClick = { [weak self] in self?.toggleCollapsed() }
        let expand = NSImageView(image: NSImage(systemSymbolName: "chevron.down", accessibilityDescription: nil)!)
        expand.contentTintColor = .secondaryLabelColor
        compactRow.wrap(hstack([compactDot, compactText, NSView(), expand], spacing: 9),
                        NSEdgeInsets(top: 8, left: 12, bottom: 8, right: 12))
        add(compactRow)

        // Website on / off, with the buttons that matter for each.
        let siteText = vstack([siteTitle, siteDetail], spacing: 1)
        siteBox.wrap(hstack([siteDot, siteText, NSView(), siteButtons], spacing: 10),
                     NSEdgeInsets(top: 9, left: 12, bottom: 9, right: 10))
        add(siteBox)
        renderSite()

        // Stat tiles
        let tileRow = NSStackView()
        tileRow.distribution = .fillEqually
        tileRow.spacing = 8
        for _ in 0..<4 {
            let v = label("–", size: 24, weight: .bold)
            v.font = roundedFont(24, .bold)
            let c = label("", size: 10.5, weight: .medium, color: .secondaryLabelColor)
            v.alignment = .center
            c.alignment = .center
            let inside = vstack([v, c], spacing: 0)
            inside.alignment = .centerX
            let box = Fill(NSColor.labelColor.withAlphaComponent(0.06), radius: 12)
            box.wrap(inside, NSEdgeInsets(top: 8, left: 2, bottom: 8, right: 2))
            tileRow.addArrangedSubview(box)
            tiles.append((box, v, c))
        }
        add(tileRow)

        // Near Kirkland: commutable jobs are top priority. Click to open that section.
        nearBar.toolTip = "Jobs within about 45 minutes of Kirkland. Click to see them all."
        nearBar.onClick = { [weak self] in self?.openSection("near") }
        let pin = NSImageView(image: NSImage(systemSymbolName: "mappin.circle.fill", accessibilityDescription: nil)!
            .withSymbolConfiguration(.init(pointSize: 17, weight: .semibold))!)
        pin.contentTintColor = .systemGreen
        let chevron = NSImageView(image: NSImage(systemSymbolName: "chevron.right", accessibilityDescription: nil)!)
        chevron.contentTintColor = .secondaryLabelColor
        nearBar.wrap(hstack([pin, vstack([nearText, nearDetail], spacing: 1), NSView(), chevron], spacing: 10),
                     NSEdgeInsets(top: 9, left: 10, bottom: 9, right: 12))
        add(nearBar)

        // Today's top 5
        let topHeader = sectionLabel("TODAY'S TOP 5")
        add(topHeader)
        stack.setCustomSpacing(4, after: topHeader)
        rows.orientation = .vertical
        rows.alignment = .leading
        rows.spacing = 0
        add(rows, width: inner + 12)   // rows bleed slightly so hover highlights line up with the edges
        add(footer)
        fullViews = [siteBox, tileRow, nearBar, topHeader, rows, footer]
        applyCollapsed()

        // Remember where it was dragged; default to the top-right corner.
        if !window.setFrameUsingName("JobFinderWidget"), let screen = NSScreen.main {
            let f = screen.visibleFrame
            window.setFrameTopLeftPoint(NSPoint(x: f.maxX - width - 24, y: f.maxY - 24))
        }
        window.setFrameAutosaveName("JobFinderWidget")
        resizeToFit()
        window.orderFrontRegardless()
    }

    func contextMenu() -> NSMenu {
        let m = NSMenu()
        m.addItem(withTitle: "Search for new jobs now", action: #selector(searchNow), keyEquivalent: "").target = self
        m.addItem(withTitle: "Open the website", action: #selector(openApp), keyEquivalent: "").target = self
        m.addItem(withTitle: "Stop the website", action: #selector(stopWebsite), keyEquivalent: "").target = self
        m.addItem(withTitle: "Show last search log", action: #selector(showLog), keyEquivalent: "").target = self
        m.addItem(withTitle: "Collapse / expand", action: #selector(toggleCollapsed), keyEquivalent: "").target = self
        m.addItem(.separator())
        m.addItem(withTitle: "Quit widget", action: #selector(quit), keyEquivalent: "").target = self
        return m
    }

    func resizeToFit() {
        stack.layoutSubtreeIfNeeded()
        let h = stack.fittingSize.height
        var f = window.frame
        let top = f.maxY
        f.size = NSSize(width: width, height: h)
        f.origin.y = top - h
        window.setFrame(f, display: true)
    }

    // MARK: Collapsing

    @objc func toggleCollapsed() {
        collapsed.toggle()
        UserDefaults.standard.set(collapsed, forKey: "collapsed")
        applyCollapsed()
        resizeToFit()
    }

    func applyCollapsed() {
        fullViews.forEach { $0.isHidden = collapsed }
        compactRow.isHidden = !collapsed
        collapseButton.image = NSImage(systemSymbolName: collapsed ? "chevron.down.circle" : "chevron.up.circle",
                                       accessibilityDescription: nil)?
            .withSymbolConfiguration(.init(pointSize: 22, weight: .medium))
        collapseButton.toolTip = collapsed ? "Show everything" : "Collapse to one line"
        renderCompact()
    }

    /// "Website ON · 12 near Kirkland · 1/5 applied"
    func renderCompact() {
        let siteText: String
        switch site {
        case .checking: siteText = "Website…"; compactDot.color = .systemGray
        case .on: siteText = "Website ON"; compactDot.color = .systemGreen
        case .off: siteText = "Website OFF"; compactDot.color = .systemGray
        case .outdated: siteText = "Website ON (old)"; compactDot.color = .systemOrange
        }
        var parts = [siteText]
        if let s = summary {
            parts.append("\(s.near_to_review ?? 0) near Kirkland")
            parts.append("\(s.applied_today)/\(s.goal) applied")
        }
        compactText.stringValue = parts.joined(separator: " · ")
    }

    // MARK: Website status

    func refreshSite() {
        checkSite { [weak self] state in
            guard let self = self, state != self.site else { return }
            self.site = state
            self.renderSite()
        }
        reloadIfMarkedOnSite()
    }

    /// The website touches data/status_changed when you mark a job there (applied, not for me...).
    /// Reload the numbers when that happens, instead of waiting for the 5 minute refresh.
    var lastStatusChange: Date?
    func reloadIfMarkedOnSite() {
        let path = "\(projectDir)/data/status_changed"
        guard let changed = (try? FileManager.default.attributesOfItem(atPath: path))?[.modificationDate] as? Date
        else { return }
        if let last = lastStatusChange, changed > last {
            if loading { return }   // busy; catch it on the next check
            refresh()
        }
        lastStatusChange = changed
    }

    func renderSite() {
        siteButtons.arrangedSubviews.forEach { $0.removeFromSuperview() }
        switch site {
        case .checking:
            siteDot.color = .systemGray
            siteTitle.stringValue = "Website: checking…"
            siteDetail.stringValue = ""
            siteBox.color = NSColor.labelColor.withAlphaComponent(0.06)
            siteBox.border = nil
        case .on:
            siteDot.color = .systemGreen
            siteTitle.stringValue = "Website is ON"
            siteTitle.textColor = .labelColor
            siteDetail.stringValue = "Running in the background"
            siteBox.color = NSColor.systemGreen.withAlphaComponent(0.12)
            siteBox.border = NSColor.systemGreen.withAlphaComponent(0.45)
            siteButtons.addArrangedSubview(textButton("Open", target: self, action: #selector(openApp), primary: true))
            siteButtons.addArrangedSubview(textButton("Stop", target: self, action: #selector(stopWebsite)))
        case .off:
            siteDot.color = .systemGray
            siteTitle.stringValue = "Website is OFF"
            siteTitle.textColor = .labelColor
            siteDetail.stringValue = "Not using any memory or battery"
            siteBox.color = NSColor.labelColor.withAlphaComponent(0.06)
            siteBox.border = .separatorColor
            siteButtons.addArrangedSubview(textButton("Start", target: self, action: #selector(openApp), primary: true))
        case .outdated:
            siteDot.color = .systemOrange
            siteTitle.stringValue = "Website is ON (old version)"
            siteTitle.textColor = .labelColor
            siteDetail.stringValue = "Restart it to get the newest features"
            siteBox.color = NSColor.systemOrange.withAlphaComponent(0.14)
            siteBox.border = NSColor.systemOrange.withAlphaComponent(0.5)
            siteButtons.addArrangedSubview(textButton("Restart", target: self, action: #selector(restartWebsite), primary: true))
        }
        siteBox.toolTip = site == .checking ? nil : "\(siteURL.absoluteString) · runs until you click Stop (closing the browser tab doesn't stop it)"
        renderCompact()
    }

    /// Check a few times after starting / stopping, so the bar flips as soon as it happens.
    func recheckSoon() {
        for delay in [0.7, 1.5, 3.0, 5.0] {
            DispatchQueue.main.asyncAfter(deadline: .now() + delay) { [weak self] in self?.refreshSite() }
        }
    }

    @objc func stopWebsite() {
        siteTitle.stringValue = "Stopping…"
        stopSite { [weak self] in self?.recheckSoon() }
    }

    @objc func restartWebsite() {
        siteTitle.stringValue = "Restarting…"
        stopSite { [weak self] in
            DispatchQueue.main.asyncAfter(deadline: .now() + 1.2) {
                self?.openSection(nil)
                self?.recheckSoon()
            }
        }
    }

    // MARK: Data

    func refresh() {
        if loading { return }
        loading = true
        runJobFinder(["summary"]) { [weak self] code, data, err in
            guard let self = self else { return }
            self.loading = false
            if code == 0, let s = try? JSONDecoder().decode(Summary.self, from: data) {
                self.summary = s
                self.render(s)
                self.maybeStartDaily(s)
            } else {
                // Usually the database is busy mid-search; try again shortly.
                self.status.stringValue = "Couldn't load, retrying…"
                self.status.toolTip = err.split(separator: "\n").last.map(String.init)
                DispatchQueue.main.asyncAfter(deadline: .now() + 60) { self.refresh() }
            }
        }
    }

    func maybeStartDaily(_ s: Summary) {
        guard dailyProcess == nil, !s.running else { return }
        let now = Date()
        guard Calendar.current.component(.hour, from: now) >= s.daily_hour else { return }
        if let last = s.last_fetch, Calendar.current.isDateInToday(Date(timeIntervalSince1970: last)) { return }
        // Only one automatic try per day, even if it fails.
        let today = ISO8601DateFormatter.string(from: now, timeZone: .current, formatOptions: [.withFullDate])
        if UserDefaults.standard.string(forKey: "lastAutoRun") == today { return }
        UserDefaults.standard.set(today, forKey: "lastAutoRun")
        startDaily()
    }

    func startDaily() {
        guard dailyProcess == nil else { return }
        if summary?.running == true {
            status.stringValue = "A search is already running"
            return
        }
        dailyProcess = runJobFinder(["daily"], logPath: dailyLog) { [weak self] _, _, _ in
            self?.dailyProcess = nil
            self?.refresh()
        }
        status.stringValue = "Searching for jobs…"
        pollProgress()
    }

    /// While a search runs, show its latest progress line at the bottom.
    func pollProgress() {
        guard dailyProcess != nil || summary?.running == true else { return }
        // Our own search logs to daily.log; one started from the website logs to last_run.log.
        let log = dailyProcess != nil ? dailyLog : "\(projectDir)/data/last_run.log"
        if let text = try? String(contentsOfFile: log, encoding: .utf8),
           let last = text.split(separator: "\n").last(where: { !$0.trimmingCharacters(in: .whitespaces).isEmpty }) {
            footer.stringValue = "⏳ " + last.trimmingCharacters(in: .whitespaces)
            footer.textColor = .labelColor
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in self?.pollProgress() }
    }

    func render(_ s: Summary) {
        let fmt = DateFormatter()
        if s.running || dailyProcess != nil {
            status.stringValue = "Searching for new jobs…"
            status.textColor = .controlAccentColor
            pollProgress()
        } else if let last = s.last_fetch {
            let d = Date(timeIntervalSince1970: last)
            fmt.dateFormat = Calendar.current.isDateInToday(d) ? "'Searched today at' h:mm a" : "'Last searched' MMM d"
            status.stringValue = fmt.string(from: d)
            status.textColor = .secondaryLabelColor
        } else {
            status.stringValue = "No searches yet"
            status.textColor = .secondaryLabelColor
        }
        status.toolTip = nil

        set(0, "\(s.new_today)", "new today", tip: "\(s.new_today_swe) software, \(s.new_today_people) PM & sales engineering")
        set(1, "\(s.great_today)", "great today", tip: "New today and scored \(s.great_score)+ by Claude",
            color: s.great_today > 0 ? .systemGreen : .labelColor)
        switch s.days_since_applied {
        case nil: set(2, "–", "never applied")
        case 0?: set(2, "Today", "last applied", color: .systemGreen)
        case 1?: set(2, "1 day", "since applied")
        case let d?: set(2, "\(d) days", "since applied", color: d >= 3 ? .systemOrange : .labelColor,
                         tint: d >= 3 ? .systemOrange : nil)
        }
        let met = s.applied_today >= s.goal
        set(3, "\(s.applied_today)/\(s.goal)", met ? "goal met!" : "applied today", tip: "Daily goal: \(s.goal) applications",
            color: met ? .systemGreen : .labelColor, tint: met ? .systemGreen : nil)

        let near = s.near_to_review ?? 0, nearNew = s.near_new_today ?? 0
        nearText.stringValue = near == 0 ? "No jobs near Kirkland to review" : "\(near) jobs near Kirkland to review"
        var parts: [String] = []
        if nearNew > 0 { parts.append("\(nearNew) new today") }
        nearDetail.stringValue = parts.isEmpty ? "Click to see them" : parts.joined(separator: "  ·  ")

        rows.arrangedSubviews.forEach { $0.removeFromSuperview() }
        if s.top.isEmpty {
            rows.addArrangedSubview(label("Nothing to review. Search for new jobs, or widen filters on the site.",
                                          size: 12.5, color: .secondaryLabelColor))
        }
        for (i, job) in s.top.enumerated() {
            if i > 0 {
                let line = Fill(.separatorColor, radius: 0)
                rows.addArrangedSubview(line)
                NSLayoutConstraint.activate([line.heightAnchor.constraint(equalToConstant: 1),
                                             line.widthAnchor.constraint(equalToConstant: inner - 4)])
                rows.setCustomSpacing(0, after: line)
                line.leadingAnchor.constraint(equalTo: rows.leadingAnchor, constant: 8).isActive = true
            }
            rows.addArrangedSubview(row(job))
        }
        if dailyProcess == nil && !s.running {
            footer.stringValue = "Click a job to open it   ✓ applied   ✕ not for me"
            footer.textColor = .secondaryLabelColor
        }
        renderCompact()
        resizeToFit()
    }

    func set(_ i: Int, _ value: String, _ caption: String, tip: String? = nil, color: NSColor = .labelColor,
             tint: NSColor? = nil) {
        tiles[i].value.stringValue = value
        tiles[i].value.textColor = color
        tiles[i].caption.stringValue = caption
        tiles[i].box.toolTip = tip
        tiles[i].box.color = (tint ?? .labelColor).withAlphaComponent(tint == nil ? 0.06 : 0.14)
    }

    func row(_ job: TopJob) -> NSView {
        let r = ClickRow()
        r.toolTip = job.reason
        if let u = job.url, let url = URL(string: u) { r.onClick = { openInBrowser(url) } }

        let score = Int((job.fit ?? 0).rounded())
        let badgeColor: NSColor = score >= 80 ? .systemGreen : score >= 60 ? .systemBlue : .systemGray
        let badgeText = label("\(score)", size: 13, weight: .bold, color: .white)
        badgeText.font = roundedFont(13.5, .bold)
        badgeText.alignment = .center
        let badge = Fill(badgeColor, radius: 7)
        badge.wrap(badgeText, NSEdgeInsets(top: 3, left: 2, bottom: 3, right: 2))
        badge.toolTip = job.ai_score != nil ? "Claude's fit score" : "Estimated fit (not scored by Claude yet)"
        badge.translatesAutoresizingMaskIntoConstraints = false
        badge.widthAnchor.constraint(equalToConstant: 34).isActive = true

        let title = label(job.title ?? "Untitled", size: 13.5, weight: .semibold)
        var bits = [job.company ?? "", (job.near_home == true ? "📍" : "") + shortLocation(job.location)]
        if job.track == "people" { bits.append("PM/SE") }
        if job.closing_soon == true {
            bits.insert("⏰ Closing soon", at: 0)   // first, so it never gets cut off
        } else if let d = job.open_days {
            bits.append("up \(Int(d))d")
        }
        let sub = label(bits.filter { !$0.isEmpty }.joined(separator: " · "), size: 12,
                        color: job.closing_soon == true ? .systemOrange : .secondaryLabelColor)
        let text = vstack([title, sub], spacing: 2)

        var buttons: [NSView] = []
        let applied = symbolButton("checkmark.circle", tip: "Mark applied", target: self, action: #selector(markApplied(_:)), size: 17)
        let skip = symbolButton("xmark.circle", tip: "Not for me", target: self, action: #selector(markHidden(_:)), size: 17)
        applied.identifier = NSUserInterfaceItemIdentifier(job.id)
        skip.identifier = NSUserInterfaceItemIdentifier(job.id)
        buttons += [applied, skip]

        let h = hstack([badge, text, NSView()] + buttons, spacing: 10)
        h.setCustomSpacing(6, after: buttons[buttons.count - 2])
        r.wrap(h, NSEdgeInsets(top: 8, left: 6, bottom: 8, right: 6))
        r.widthAnchor.constraint(equalToConstant: inner + 12).isActive = true
        return r
    }

    func shortLocation(_ loc: String?) -> String {
        guard let loc = loc, !loc.isEmpty else { return "" }
        let first = loc.split(separator: ";").first.map(String.init) ?? loc
        let more = loc.contains(";") ? " +more" : ""
        var s = first
        for (long, short) in [(", Washington", ", WA"), (", United States", ""), (", USA", ""), (", US", ""), (", us", "")] {
            s = s.replacingOccurrences(of: long, with: short)
        }
        return s.trimmingCharacters(in: CharacterSet(charactersIn: " ,")) + more
    }

    // MARK: Actions

    func mark(_ sender: NSButton, _ status: String) {
        guard let id = sender.identifier?.rawValue else { return }
        // Hide the row right away; the refresh brings in the next job.
        var v: NSView? = sender
        while let cur = v, !(cur is ClickRow) { v = cur.superview }
        v?.isHidden = true
        runJobFinder(["mark", id, status]) { [weak self] _, _, _ in self?.refresh() }
    }

    @objc func markApplied(_ sender: NSButton) { mark(sender, "applied") }
    @objc func markHidden(_ sender: NSButton) { mark(sender, "hidden") }
    @objc func searchNow() { startDaily() }
    @objc func openApp() {
        openSection(nil)
        recheckSoon()
    }

    /// Runs the desktop Job Finder app's launcher script, which starts the website if needed and then
    /// opens it in Chrome. The script is run directly (not through Finder / LaunchServices, which could
    /// fail without saying anything), so the widget can show what happened.
    func openSection(_ section: String?) {
        let launcher = "\(home)/Desktop/Job Finder.app/Contents/MacOS/launcher"
        guard FileManager.default.isExecutableFile(atPath: launcher) else {
            siteTitle.stringValue = "Can't find Job Finder.app"
            siteDetail.stringValue = "It should be on the Desktop"
            return
        }
        if site != .on {
            siteTitle.stringValue = "Starting the website…"
            siteDetail.stringValue = "Takes a few seconds"
        }
        let p = Process()
        p.executableURL = URL(fileURLWithPath: "/bin/bash")
        p.arguments = [launcher] + (section.map { [$0] } ?? [])
        var env = ProcessInfo.processInfo.environment
        env["PATH"] = "\(home)/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        p.environment = env
        let log = "\(projectDir)/data/launcher.log"
        FileManager.default.createFile(atPath: log, contents: nil)
        let fh = FileHandle(forWritingAtPath: log)
        p.standardOutput = fh
        p.standardError = fh
        p.terminationHandler = { [weak self] proc in
            DispatchQueue.main.async {
                guard let self = self else { return }
                if proc.terminationStatus != 0 {
                    self.siteTitle.stringValue = "The website didn't start"
                    self.siteDetail.stringValue = "Details: job-finder/data/server.log"
                }
                self.refreshSite()
            }
        }
        do {
            try p.run()
        } catch {
            siteTitle.stringValue = "The website didn't start"
            siteDetail.stringValue = error.localizedDescription
        }
        recheckSoon()
    }
    @objc func showLog() { NSWorkspace.shared.open(URL(fileURLWithPath: dailyLog)) }
    @objc func quit() { NSApp.terminate(nil) }
}

let app = NSApplication.shared
let delegate = Widget()
app.delegate = delegate
app.setActivationPolicy(.accessory)
app.run()
