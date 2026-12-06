import SwiftUI
import WidgetKit

/// The JobLive extension: the customer's ongoing job as a Live Activity (#597).
@main
struct JobLiveBundle: WidgetBundle {
  var body: some Widget {
    JobLiveActivityWidget()
  }
}
