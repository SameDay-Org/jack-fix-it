import ActivityKit
import ExpoModulesCore
import Foundation

/// The content JavaScript sends (`LiveActivityContent`, src/features/jobs/liveActivity.ts).
struct LiveActivityContentRecord: Record {
  @Field var jobPublicCode: String = ""
  @Field var stage: String = ""
  @Field var etaSeconds: Int? = nil
  @Field var distanceMeters: Int? = nil
  @Field var progress: Double = 0
  @Field var updatedAt: String = ""

  var state: JobActivityAttributes.ContentState {
    JobActivityAttributes.ContentState(
      jobPublicCode: jobPublicCode,
      stage: stage,
      etaSeconds: etaSeconds,
      distanceMeters: distanceMeters,
      progress: progress,
      updatedAt: updatedAt
    )
  }
}

/// ActivityKit for the customer's ongoing job (#597): starts, updates and ends its Live Activity,
/// and hands JavaScript each push token ActivityKit gives one (`onPushToken`, hex, as the API
/// keeps it for its APNs updates). Activities are started with push updates on (`.token`).
public final class LiveActivityModule: Module {
  /// Activities whose push tokens are already followed. `startActivity` (the JavaScript thread) and
  /// `OnStartObserving` (an async function) reach it from different threads: under `followedLock`.
  private var followed = Set<String>()
  private let followedLock = NSLock()

  public func definition() -> ModuleDefinition {
    Name("LiveActivity")

    Events("onPushToken")

    Function("areActivitiesEnabled") { () -> Bool in
      ActivityAuthorizationInfo().areActivitiesEnabled
    }

    Function("listActivities") { () -> [[String: Any]] in
      Self.shownActivities().map { activity in
        [
          "id": activity.id,
          "jobId": activity.attributes.jobId,
          "startedAt": activity.attributes.startedAt,
        ]
      }
    }

    Function("startActivity") {
      (jobId: String, language: String, startedAt: Double, content: LiveActivityContentRecord)
        throws -> String in
      let activity = try Activity.request(
        attributes: JobActivityAttributes(jobId: jobId, language: language, startedAt: startedAt),
        content: ActivityContent(state: content.state, staleDate: nil),
        pushType: .token
      )
      self.followPushTokens(of: activity)
      return activity.id
    }

    AsyncFunction("updateActivity") { (id: String, content: LiveActivityContentRecord) async in
      await Self.activity(id)?.update(ActivityContent(state: content.state, staleDate: nil))
    }

    AsyncFunction("endActivity") { (id: String) async in
      await Self.activity(id)?.end(nil, dismissalPolicy: .immediate)
    }

    // A listener came: the tokens of activities started at an earlier launch reach it too.
    OnStartObserving {
      Self.shownActivities().forEach { self.followPushTokens(of: $0) }
    }
  }

  /// The activities still on screen (not ended or dismissed).
  private static func shownActivities() -> [Activity<JobActivityAttributes>] {
    Activity<JobActivityAttributes>.activities.filter {
      $0.activityState == .active || $0.activityState == .stale
    }
  }

  private static func activity(_ id: String) -> Activity<JobActivityAttributes>? {
    Activity<JobActivityAttributes>.activities.first { $0.id == id }
  }

  /// Sends each token of `activity`, the current one first; ActivityKit may replace it any time.
  private func followPushTokens(of activity: Activity<JobActivityAttributes>) {
    followedLock.lock()
    let isNew = followed.insert(activity.id).inserted
    followedLock.unlock()
    guard isNew else { return }
    let activityId = activity.id
    let jobId = activity.attributes.jobId
    Task { [weak self] in
      for await data in activity.pushTokenUpdates {
        let token = data.map { String(format: "%02x", $0) }.joined()
        self?.sendEvent("onPushToken", ["activityId": activityId, "jobId": jobId, "token": token])
      }
    }
  }
}
