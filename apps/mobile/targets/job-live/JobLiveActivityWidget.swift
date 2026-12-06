import ActivityKit
import SwiftUI
import WidgetKit

/// Points, on the app's 4-pt grid.
private enum Layout {
  static let padding: CGFloat = 16
  static let spacing: CGFloat = 8
  static let ringSize: CGFloat = 20
  static let ringWidth: CGFloat = 3
  /// A ring starts at twelve o'clock.
  static let ringStart = Angle.degrees(-90)
}

/// What the activity shows, worded in the language it started in. Only the job's public code,
/// the stage, the progress, the time left and the distance left: never a name, an address, the
/// arrival code or an amount (the content state holds none).
struct JobLiveContent {
  private static let onTheWay = "on_the_way"
  private static let minutesPlaceholder = "{{minutes}}"
  private static let milesPlaceholder = "{{miles}}"
  private static let secondsPerMinute = 60.0
  // The live map's miles (src/features/jobs/map/tracking.ts, formatMiles; a jest test keeps the
  // two the same): one decimal under ten miles ("1.4 mi"), whole miles from there ("12 mi").
  static let metersPerMile = 1609.344
  static let wholeMilesFrom = 10.0

  let code: String
  let stage: String
  /// From 0 to 1.
  let progress: Double
  /// "Arriving in 8 min" with a time, "Your pro is on the way" on the way without one, else nil.
  let etaLine: String?
  /// "8 min" for the compact Dynamic Island; nil without a time.
  let etaShort: String?
  /// "0.2 mi away" on the way with a distance, else nil.
  let distanceLine: String?
  /// The stage's SF Symbol.
  let symbol: String

  init(state: JobActivityAttributes.ContentState, language: String) {
    let words = JobLiveCopy.strings(for: language)
    code = state.jobPublicCode
    stage = words["stage.\(state.stage)"] ?? ""
    progress = min(max(state.progress, 0), 1)
    symbol = Self.symbol(for: state.stage)
    if let seconds = state.etaSeconds {
      let minutes = String(Self.minutes(seconds))
      etaLine = words["eta"]?.replacingOccurrences(of: Self.minutesPlaceholder, with: minutes)
      etaShort = words["etaShort"]?.replacingOccurrences(of: Self.minutesPlaceholder, with: minutes)
    } else {
      etaLine = state.stage == Self.onTheWay ? words["etaUnknown"] : nil
      etaShort = nil
    }
    if state.stage == Self.onTheWay, let meters = state.distanceMeters {
      let miles = Self.miles(meters, language: language)
      distanceLine = words["distance"]?.replacingOccurrences(of: Self.milesPlaceholder, with: miles)
    } else {
      distanceLine = nil
    }
  }

  /// Whole minutes, at least one, as the job screen rounds the route's time left.
  static func minutes(_ seconds: Int) -> Int {
    max(1, Int((Double(seconds) / secondsPerMinute).rounded()))
  }

  /// Meters as the live map writes miles: "0.2", "1.4", "12", in the device's own locale when it
  /// speaks `language` (its region's digits), else in `language` alone, as the app's formatLocale.
  static func miles(_ meters: Int, language: String) -> String {
    let miles = Double(meters) / metersPerMile
    let digits = miles < wholeMilesFrom ? 1 : 0
    let formatter = NumberFormatter()
    formatter.numberStyle = .decimal
    formatter.minimumFractionDigits = digits
    formatter.maximumFractionDigits = digits
    // Ties away from zero, as JavaScript's Intl.NumberFormat rounds.
    formatter.roundingMode = .halfUp
    let device = Locale.current
    formatter.locale =
      device.language.languageCode?.identifier == language ? device : Locale(identifier: language)
    return formatter.string(from: NSNumber(value: miles)) ?? String(format: "%.\(digits)f", miles)
  }

  private static func symbol(for stage: String) -> String {
    switch stage {
    case "on_the_way": return "car.fill"
    case "arrived": return "mappin.circle.fill"
    case "working": return "wrench.and.screwdriver.fill"
    default: return "checkmark.circle.fill"
    }
  }
}

/// The customer's ongoing job (#597) on the lock screen and in the Dynamic Island. Words from the
/// app's catalogs (`JobLiveCopy`), colors from its tokens (`JobLiveTheme`), both written at
/// prebuild by plugins/live-activity.
struct JobLiveActivityWidget: Widget {
  var body: some WidgetConfiguration {
    ActivityConfiguration(for: JobActivityAttributes.self) { context in
      LockScreenView(
        content: JobLiveContent(state: context.state, language: context.attributes.language)
      )
      .activityBackgroundTint(JobLiveTheme.navy900)
      .activitySystemActionForegroundColor(JobLiveTheme.white)
    } dynamicIsland: { context in
      let content = JobLiveContent(state: context.state, language: context.attributes.language)
      return DynamicIsland {
        DynamicIslandExpandedRegion(.leading) {
          Label {
            Text(content.code).foregroundColor(JobLiveTheme.white)
          } icon: {
            Image(systemName: content.symbol).foregroundColor(JobLiveTheme.green500)
          }
          .font(.caption)
        }
        DynamicIslandExpandedRegion(.trailing) {
          if let eta = content.etaShort {
            EtaText(text: eta)
          }
        }
        DynamicIslandExpandedRegion(.bottom) {
          VStack(alignment: .leading, spacing: Layout.spacing) {
            Text(content.stage).font(.headline).foregroundColor(JobLiveTheme.white)
            JobProgressBar(progress: content.progress)
            EtaRow(content: content)
          }
        }
      } compactLeading: {
        Image(systemName: content.symbol)
          .foregroundColor(JobLiveTheme.green500)
          .accessibilityLabel(Text(content.stage))
      } compactTrailing: {
        if let eta = content.etaShort {
          EtaText(text: eta)
        } else {
          ProgressRing(progress: content.progress)
        }
      } minimal: {
        ProgressRing(progress: content.progress)
          .accessibilityLabel(Text(content.stage))
      }
      .keylineTint(JobLiveTheme.green500)
    }
  }
}

private struct LockScreenView: View {
  let content: JobLiveContent

  var body: some View {
    VStack(alignment: .leading, spacing: Layout.spacing) {
      HStack(alignment: .firstTextBaseline, spacing: Layout.spacing) {
        Image(systemName: content.symbol).foregroundColor(JobLiveTheme.green500)
        Text(content.stage).font(.headline).foregroundColor(JobLiveTheme.white)
        Spacer(minLength: Layout.spacing)
        Text(content.code).font(.caption).foregroundColor(JobLiveTheme.gray50)
      }
      JobProgressBar(progress: content.progress)
      EtaRow(content: content)
    }
    .padding(Layout.padding)
  }
}

/// The time left and the distance left on one line, so the distance adds no height. The time
/// gives way first: the distance never cuts.
private struct EtaRow: View {
  let content: JobLiveContent

  var body: some View {
    if content.etaLine != nil || content.distanceLine != nil {
      HStack(alignment: .firstTextBaseline, spacing: Layout.spacing) {
        if let line = content.etaLine {
          Text(line).font(.subheadline).foregroundColor(JobLiveTheme.gray50).lineLimit(1)
        }
        Spacer(minLength: Layout.spacing)
        if let distance = content.distanceLine {
          Text(distance)
            .font(.subheadline.weight(.semibold))
            .foregroundColor(JobLiveTheme.white)
            .lineLimit(1)
            .fixedSize()
        }
      }
    }
  }
}

private struct EtaText: View {
  let text: String

  var body: some View {
    Text(text).font(.caption.weight(.semibold)).foregroundColor(JobLiveTheme.green500)
  }
}

private struct JobProgressBar: View {
  let progress: Double

  var body: some View {
    ProgressView(value: progress)
      .progressViewStyle(.linear)
      .tint(JobLiveTheme.green500)
  }
}

private struct ProgressRing: View {
  let progress: Double

  var body: some View {
    ZStack {
      Circle().stroke(JobLiveTheme.navy700, lineWidth: Layout.ringWidth)
      Circle()
        .trim(from: 0, to: progress)
        .stroke(
          JobLiveTheme.green500,
          style: StrokeStyle(lineWidth: Layout.ringWidth, lineCap: .round)
        )
        .rotationEffect(Layout.ringStart)
    }
    .frame(width: Layout.ringSize, height: Layout.ringSize)
    .accessibilityElement()
    .accessibilityValue(Text(progress, format: .percent))
  }
}
