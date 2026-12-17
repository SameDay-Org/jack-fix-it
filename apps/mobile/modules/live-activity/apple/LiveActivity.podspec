# The customer's ongoing job as an iPhone Live Activity (#597): the app's side of ActivityKit.
# A local Expo module, autolinked from modules/; the widget is the JobLive extension
# (plugins/live-activity). A change here needs a new dev build.
Pod::Spec.new do |s|
  s.name           = 'LiveActivity'
  s.version        = '1.0.0'
  s.summary        = "ActivityKit for the customer's ongoing job"
  s.description    = s.summary
  s.author         = ''
  s.homepage       = 'https://docs.expo.dev/modules/'
  # ExpoModulesCore's minimum, which autolinking gives local pods anyway (ActivityKit's content
  # API, ActivityContent, needs 16.2).
  s.platforms      = { :ios => '16.4' }
  s.source         = { git: '' }
  s.static_framework = true
  s.dependency 'ExpoModulesCore'
  s.frameworks     = 'ActivityKit'
  # Swift 5 mode: the push token loop runs in a Task outside strict concurrency checking.
  s.swift_version  = '5.9'
  s.pod_target_xcconfig = { 'DEFINES_MODULE' => 'YES' }
  s.source_files   = '**/*.swift'
end
