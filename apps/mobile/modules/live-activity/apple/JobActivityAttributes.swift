import ActivityKit
import Foundation

/// The customer's ongoing job as a Live Activity (#597). The app (modules/live-activity) and the
/// widget extension (targets/job-live) each compile this file: ActivityKit pairs an activity with
/// its widget by this type, so both copies stay identical (a test compares them).
///
/// `ContentState` decodes the API's APNs `content-state` (`LiveUpdate.as_content_state`, #596)
/// field for field, and the app sends the same fields from the live view: the job's public code,
/// the stage, the time and road left, the progress and when the view was made. Never a name, an
/// address, the arrival code or an amount.
struct JobActivityAttributes: ActivityAttributes {
  public struct ContentState: Codable, Hashable {
    var jobPublicCode: String
    /// on_the_way, arrived, working or done_waiting_confirm.
    var stage: String
    /// Seconds left to the job's address; nil when unknown.
    var etaSeconds: Int?
    /// Meters of road left; nil when unknown.
    var distanceMeters: Int?
    /// From 0 to 1.
    var progress: Double
    /// When the API put the view together (ISO 8601).
    var updatedAt: String
  }

  /// The job's id, to find its activity again.
  var jobId: String
  /// The app's language when the activity started ("en", "es"): the widget words it in it.
  var language: String
  /// When the activity started, in milliseconds since 1970: the app ends it eight hours later.
  var startedAt: Double
}
