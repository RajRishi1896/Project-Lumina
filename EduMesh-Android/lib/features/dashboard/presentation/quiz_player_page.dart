import 'dart:async';
import 'dart:convert';
import 'dart:math';
import 'package:flutter/material.dart';
import 'package:flutter/services.dart';
import 'package:flutter_screenutil/flutter_screenutil.dart';
import 'package:edumesh_android/core/models/course.dart';
import 'package:edumesh_android/core/models/resource_model.dart';
import 'package:edumesh_android/core/services/course_service.dart';
import 'package:edumesh_android/core/system_ui/lumina_system_ui.dart';
import 'package:edumesh_android/core/services/mutation_queue.dart';
import 'package:edumesh_android/core/constants/app_spacing.dart';
import 'package:edumesh_android/core/navigation/lumina_transitions.dart';
import 'package:edumesh_android/features/auth/data/auth_service.dart';
import 'package:edumesh_android/shared/widgets/mini_player_controller.dart';
import 'package:edumesh_android/core/network/api_client.dart';
import 'package:edumesh_android/core/storage/db_helper.dart';
import 'package:dio/dio.dart';
import 'package:edumesh_android/features/auth/presentation/profile_picker_page.dart';
import 'package:edumesh_android/l10n/app_localizations.dart';

/// A full-screen locked-down quiz player with 4 question types
/// (MCQ, True/False, Fill-in-the-Blanks, Multi-Select).
///
/// Enforces time limits, prevents back navigation, pauses the timer when
/// backgrounded, auto-submits on detach or timeout, and grades on submission.
class QuizPlayerPage extends StatefulWidget {
  /// The course this quiz belongs to.
  final Course course;

  /// The resource metadata for this quiz.
  final CourseResource resource;

  /// The standalone resource model (for non-course quizzes).
  final ResourceModel? resourceModel;

  /// Pre-loaded quiz data (offline path).
  final Map<String, dynamic>? quizData;

  /// Called when the student passes (score >= passThreshold).
  final VoidCallback? onComplete;

  /// Called when the student fails the quiz.
  final VoidCallback? onFail;

  const QuizPlayerPage({
    super.key,
    required this.course,
    required this.resource,
    this.resourceModel,
    this.quizData,
    this.onComplete,
    this.onFail,
  });

  /// Creates a [QuizPlayerPage] for a standalone [ResourceModel] quiz.
  /// If [quizData] is provided (e.g. from a local file), the API fetch is skipped.
  factory QuizPlayerPage.fromResource(ResourceModel resource, {Map<String, dynamic>? quizData}) {
    return QuizPlayerPage(
      course: Course(
        id: resource.id,
        title: resource.title,
        subject: resource.subject,
        grade: int.tryParse(resource.grade) ?? 0,
        language: 'en',
        published: 1,
      ),
      resource: CourseResource(
        id: resource.id,
        courseId: resource.id,
        resourceType: CourseType.quiz,
        title: resource.title,
        fileSize: 0,
        position: 0,
      ),
      resourceModel: resource,
      quizData: quizData,
    );
  }

  @override
  State<QuizPlayerPage> createState() => _QuizPlayerPageState();
}

class _QuizPlayerPageState extends State<QuizPlayerPage> {
  final _sessionGeneration = ApiClient.sessionGeneration;
  Quiz? _quiz;
  List<QuizQuestion> _questions = [];
  final Map<int, String?> _answers = {};
  final Map<int, List<String>> _multiAnswers = {};
  int _currentIndex = 0;
  int _secondsRemaining = 0;
  Timer? _timer;
  bool _submitted = false;
  bool _passed = false;
  double _score = 0.0;
  bool _showResults = false;
  bool _loading = true;
  bool _loadFailed = false;
  bool _authFailed = false;
  final Map<int, bool> _correctAnswers = {};
  // Selection identity is the tapped option INDEX, not its text: two options
  // with identical text must stay independently selectable.
  final Map<int, int> _selectedOption = {};
  final Map<int, Set<int>> _multiSelected = {};
  late final String _startedAt;
  int _totalTimeSeconds = 0;
  bool _isPaused = false;
  late final AppLifecycleListener _lifecycleListener;
  final TextEditingController _fillController = TextEditingController();
  double _bestScore = 0.0;
  int _totalAttempts = 0;
  Map<String, dynamic> _answerKey = {};

  bool get _isStandalone => widget.resourceModel != null;

  @override
  void initState() {
    super.initState();
    _enableSecure();
    _startedAt = DateTime.now().toIso8601String();
    MiniPlayerController().setQuizActive(true);
    _lifecycleListener = AppLifecycleListener(
      onPause: _onAppPaused,
      onDetach: _onAppDetached,
      onResume: _onAppResumed,
    );
    _loadQuiz();
  }

  void _enableSecure() {
    LuminaSystemUi.push(
      orientations: const [
        DeviceOrientation.portraitUp,
        DeviceOrientation.portraitDown,
      ],
      mode: SystemUiMode.immersiveSticky,
    );
  }

  void _onAppPaused() {
    if (_submitted || _isPaused) return;
    if (_timer != null && _secondsRemaining > 0 && _quiz!.timeLimitMinutes > 0) {
      _timer!.cancel();
      _isPaused = true;
    }
  }

  void _onAppResumed() {
    if (!_isPaused || _submitted) return;
    _isPaused = false;
    if (_secondsRemaining > 0 && _quiz!.timeLimitMinutes > 0) {
      _timer = Timer.periodic(const Duration(seconds: 1), (t) {
        if (!mounted) {
          t.cancel();
          return;
        }
        setState(() => _secondsRemaining--);
        if (_secondsRemaining <= 0) {
          t.cancel();
          _submitQuiz(autoSubmit: true);
        }
      });
    }
  }

  void _onAppDetached() {
    if (!_submitted) _submitQuiz(autoSubmit: true);
  }

  String get _quizUrl => _isStandalone
      ? '/api/quiz-resource/${widget.resourceModel!.id}'
      : '/api/courses/${widget.course.id}/quiz/${widget.resource.id}';

  /// The offline grading key from a nested or flat quiz payload.
  ///
  /// Standalone responses nest the key in `quiz._answer_key`; course and
  /// cached legacy responses can provide a top-level `_answer_key`.
  static Map<String, dynamic>? _extractAnswerKey(Map<String, dynamic> json) {
    final flat = json['_answer_key'];
    if (flat is Map) return Map<String, dynamic>.from(flat);
    final inner = json['quiz'];
    if (inner is Map) {
      final nested = inner['_answer_key'];
      if (nested is Map) return Map<String, dynamic>.from(nested);
    }
    return null;
  }

  void _applyShuffle(Quiz quiz, List<QuizQuestion> questions) {
    final mode = quiz.shuffleMode;
    if (mode == 'questions' || mode == 'both') {
      questions.shuffle(Random());
    }
    if (mode == 'options' || mode == 'both') {
      for (final q in questions) {
        if (q.type == QuizQuestionType.mcq || q.type == QuizQuestionType.multiSelect) {
          q.options.shuffle(Random());
        }
      }
    }
  }

  /// Parses [quiz], shuffles it per its mode, renders it, and starts the
  /// timer plus best-attempt fetch. Shared by all load paths.
  /// [answerKey] is the offline grading map from `_answer_key` in the quiz JSON.
  void _applyQuiz(Quiz quiz, {Map<String, dynamic>? answerKey}) {
    final questions = List<QuizQuestion>.from(quiz.questions);
    if (answerKey != null) _answerKey = answerKey;
    // Inject BEFORE shuffling: the key stores option indexes against the
    // original order (server canonical form). Injecting after the shuffle
    // mapped every index to the wrong option and broke all local grading.
    _injectAnswerKey(questions);
    // A quiz without answers cannot be corrected: fail loudly with retry
    // instead of showing an ungradeable quiz. The server always ships
    // _answer_key, so reaching here means corrupt or truncated data.
    final hasAnswers = questions.any((q) =>
        (q.correctAnswer != null && q.correctAnswer!.isNotEmpty) ||
        (q.correctAnswers != null && q.correctAnswers!.isNotEmpty));
    if (!hasAnswers) {
      if (!mounted) return;
      setState(() {
        _loadFailed = true;
        _loading = false;
      });
      return;
    }
    _applyShuffle(quiz, questions);
    if (!mounted) return;
    setState(() {
      _quiz = quiz;
      _questions = questions;
      _totalTimeSeconds = quiz.timeLimitMinutes * 60;
      _loading = false;
    });
    _startTimer();
    _fetchBestAttempt();
  }

  /// Injects the offline answer key into questions so `_isAnswerCorrect`
  /// works without a server response. Called during quiz load, before any
  /// shuffling. The key stores option indexes (server canonical form) or
  /// raw text; indexes resolve against the question's original options,
  /// mirroring [QuizQuestion.fromJson].
  void _injectAnswerKey(List<QuizQuestion> questions) {
    if (_answerKey.isEmpty) return;
    for (int i = 0; i < questions.length; i++) {
      final q = questions[i];
      final key = _answerKey[q.id];
      if (key is! Map) continue;
      final correctAnswer =
          resolveAnswerOption(q.options, key['correct_answer']) ??
              q.correctAnswer;
      final rawMulti = multiAnswerKey(key);
      List<String>? correctAnswers;
      if (rawMulti != null) {
        correctAnswers = rawMulti
            .map((e) => resolveAnswerOption(q.options, e) ?? e.toString())
            .toList();
      } else {
        correctAnswers = q.correctAnswers;
      }
      questions[i] = QuizQuestion(
        id: q.id,
        type: q.type,
        image: q.image,
        question: q.question,
        options: q.options,
        correctAnswer: correctAnswer ?? q.correctAnswer,
        correctAnswers: correctAnswers,
        explanation: q.explanation,
      );
    }
  }

  Future<void> _loadQuiz() async {
    if (widget.quizData != null) {
      _applyQuiz(Quiz.fromJson(widget.quizData!), answerKey: _extractAnswerKey(widget.quizData!));
      return;
    }

    final cacheKey = '${widget.course.id}_${widget.resource.id}';
    try {
      final resp = await ApiClient.get(_quizUrl,
          sessionGeneration: _sessionGeneration);
      if (_sessionGeneration != ApiClient.sessionGeneration) return;
      if (resp.statusCode == 200 && resp.data is Map) {
        final quizData = resp.data as Map<String, dynamic>;
        await DBHelper().cacheQuiz(cacheKey, quizData);
        _applyQuiz(Quiz.fromJson(quizData), answerKey: _extractAnswerKey(quizData));
        return;
      }
      // Logged out (or session dead): show a login prompt, not a generic
      // load error. Skips the cache: it may belong to another profile.
      if (resp.statusCode == 401 && mounted) {
        setState(() {
          _authFailed = true;
          _loadFailed = true;
          _loading = false;
        });
        return;
      }
    } on DioException catch (e) {
      if (e.response?.statusCode == 401 && mounted) {
        setState(() {
          _authFailed = true;
          _loadFailed = true;
          _loading = false;
        });
        return;
      }
    } catch (_) {}

    if (_sessionGeneration != ApiClient.sessionGeneration) return;
    final cached = await DBHelper().getCachedQuiz(cacheKey);
    if (cached != null) {
      _applyQuiz(Quiz.fromJson(cached), answerKey: _extractAnswerKey(cached));
      return;
    }

    if (!mounted) return;
    setState(() {
      _loadFailed = true;
      _loading = false;
    });
  }

  void _startTimer() {
    if (_quiz == null || _quiz!.timeLimitMinutes <= 0) return;
    _secondsRemaining = _totalTimeSeconds;
    _timer = Timer.periodic(const Duration(seconds: 1), (t) {
      if (!mounted) {
        t.cancel();
        return;
      }
      setState(() => _secondsRemaining--);
      if (_secondsRemaining <= 0) {
        t.cancel();
        _submitQuiz(autoSubmit: true);
      }
    });
  }

  String _formatTime(int seconds) {
    final m = seconds ~/ 60;
    final s = seconds % 60;
    return '${m.toString().padLeft(2, '0')}:${s.toString().padLeft(2, '0')}';
  }

  Future<void> _fetchBestAttempt() async {
    try {
      final url = _isStandalone
          ? '/api/quiz-resource/${widget.resourceModel!.id}/best-score'
          : '/student/quiz-best-score/${widget.course.id}/${widget.resource.id}';
      final resp = await ApiClient.get(url);
      if (resp.statusCode == 200 && resp.data is Map) {
        final data = resp.data as Map<String, dynamic>;
        if (mounted) {
          setState(() {
            _bestScore = (data['best_score'] as num?)?.toDouble() ?? 0.0;
            _totalAttempts = (data['attempts_count'] as num?)?.toInt() ?? 0;
          });
        }
      }
    } catch (_) {}
  }

  Future<void> _submitQuiz({bool autoSubmit = false}) async {
    if (_submitted || _sessionGeneration != ApiClient.sessionGeneration) return;
    // A detach during a failed/hung load must not record an empty attempt:
    // zero answers and no questions shown, but it still burns the attempt.
    if (_quiz == null || _questions.isEmpty) return;
    _timer?.cancel();
    _submitted = true;
    _showResults = true;

    // Local grading is only a fallback for offline when no answer key exists.
    // Server regrades everything; local score is overwritten by server response.
    int correct = 0;
    for (int i = 0; i < _questions.length; i++) {
      final q = _questions[i];
      final isCorrect = _isAnswerCorrect(i, q);
      if (isCorrect) correct++;
      _correctAnswers[i] = isCorrect;
    }
    _score = _questions.isNotEmpty ? correct / _questions.length : 0;
    _passed = _score >= (_quiz?.passThreshold ?? 0.5);

    // Paint the results screen immediately with local verdicts: the server
    // round-trip below can take seconds on a slow hub, during which the UI
    // would otherwise sit dead on the quiz screen. Server grading merges
    // over this via _applyServerResults + the final setState.
    if (mounted) setState(() {});

    final answersJson = <String, dynamic>{};
    for (int i = 0; i < _questions.length; i++) {
      answersJson[i.toString()] = {
        'answer': _answers[i],
        if (_multiAnswers[i] != null) 'multi_answers': _multiAnswers[i],
        'correct': _correctAnswers[i],
        'question_id': _questions[i].id,
      };
    }

    final attemptId =
        '${widget.course.id}_${widget.resource.id}_${DateTime.now().millisecondsSinceEpoch}';

    final studentId = (await AuthService().getUniqueUserId()) ?? '';
    if (_sessionGeneration != ApiClient.sessionGeneration) return;

    final attempt = <String, dynamic>{
      'attempt_id': attemptId,
      'student_id': studentId,
      'course_id': widget.course.id,
      'resource_id': widget.resource.id,
      'attempt_number': _totalAttempts + 1,
      'score': _score,
      'passed': _passed,
      'answers_json': jsonEncode({'answers': answersJson}),
      'started_at': _startedAt,
      'submitted_at': DateTime.now().toIso8601String(),
      'time_taken_seconds': _totalTimeSeconds - _secondsRemaining,
      'quiz_version': _quiz?.quizVersion ?? 1,
      'threshold_at_submission': _quiz?.passThreshold ?? 0.0,
    };

    final dynamic serverResponse;
    if (_isStandalone) {
      serverResponse = await CourseService()
          .submitStandaloneQuiz(widget.resourceModel!.id, attempt);
    } else {
      serverResponse = await CourseService()
          .submitQuiz(widget.course.id, widget.resource.id, attempt);
    }
    if (_sessionGeneration != ApiClient.sessionGeneration) return;
    _applyServerResults(serverResponse);

    if (_score > _bestScore) {
      if (_isStandalone) {
        unawaited(CourseService().updateStandaloneBestScore(
            widget.resourceModel!.id, _score, attemptId));
        if (mounted) {
          setState(() {
            _bestScore = _score;
            _totalAttempts++;
          });
        }
      } else {
        unawaited(MutationQueue().enqueue(
          '/student/quiz-best-score/${widget.course.id}/${widget.resource.id}',
          method: 'post',
          body: {'score': _score, 'attempt_id': attemptId},
        ));
        if (mounted) {
          setState(() {
            _bestScore = _score;
            _totalAttempts++;
          });
        }
      }
    } else {
      if (mounted) {
        setState(() => _totalAttempts++);
      }
    }

    if (_passed && widget.onComplete != null) {
      widget.onComplete!();
    } else if (!_passed && widget.onFail != null) {
      widget.onFail!();
    }

    if (mounted) setState(() {});
  }

  /// Applies the server's grading to the on-screen results.
  ///
  /// Offline quizzes include a separate answer key. When a submission is
  /// graded online, the server response is authoritative: the
  /// per-question [results] entries supply the verdicts, correct answers,
  /// and explanations, which are merged into the question list so the
  /// review screen renders exactly what the server graded.
  ///
  /// Returns whether [response] carried any server grading at all.
  bool _applyServerResults(dynamic response) {
    if (response is! Map) return false;
    final results = response['results'];
    if (results is List && results.isNotEmpty) {
      final byId = <String, Map<String, dynamic>>{};
      for (final entry in results) {
        if (entry is Map) {
          final qid = entry['question_id']?.toString() ?? '';
          if (qid.isNotEmpty) byId[qid] = Map<String, dynamic>.from(entry);
        }
      }
      final rebuilt = List<QuizQuestion>.from(_questions);
      for (int i = 0; i < rebuilt.length; i++) {
        final q = rebuilt[i];
        final entry = byId[q.id];
        if (entry == null) continue;
        _correctAnswers[i] = entry['correct'] == true;
        final rawAnswers = entry['correct_answers'];
        List<String>? correctAnswers = q.correctAnswers;
        String? correctAnswer = q.correctAnswer;
        if (rawAnswers is List && rawAnswers.isNotEmpty) {
          correctAnswers = rawAnswers.map((e) => e.toString()).toList();
          if (correctAnswers.length == 1 &&
              q.type != QuizQuestionType.multiSelect) {
            correctAnswer = correctAnswers.first;
          }
        }
        final rawExplanation = entry['explanation'];
        rebuilt[i] = QuizQuestion(
          id: q.id,
          type: q.type,
          image: q.image,
          question: q.question,
          options: q.options,
          correctAnswer: correctAnswer,
          correctAnswers: correctAnswers,
          explanation: rawExplanation is String && rawExplanation.isNotEmpty
              ? rawExplanation
              : q.explanation,
        );
      }
      _questions = rebuilt;
    }
    final serverScore = response['score'];
    if (serverScore is num) {
      _score = serverScore.toDouble();
      _passed = response['passed'] == true || response['passed'] == 1;
    }
    return true;
  }

  String _normalizeAnswer(String answer) =>
      answer.trim().toLowerCase().replaceAll(RegExp(r'\s+'), ' ');

  bool _isAnswerCorrect(int index, QuizQuestion q) {
    switch (q.type) {
      case QuizQuestionType.mcq:
      case QuizQuestionType.trueFalse:
      case QuizQuestionType.fillBlanks:
        final answer = _answers[index];
        if (answer == null || q.correctAnswer == null) return false;
        return _normalizeAnswer(answer) == _normalizeAnswer(q.correctAnswer!);
      case QuizQuestionType.multiSelect:
        final selected = _multiAnswers[index] ?? [];
        final correct = q.correctAnswers ?? [];
        if (selected.length != correct.length) return false;
        return selected.every((s) => correct.contains(s));
    }
  }

  void _goToQuestion(int index) {
    if (index < 0 || index >= _questions.length) return;
    _fillController.text = _answers[index] ?? '';
    setState(() => _currentIndex = index);
  }

  void _confirmQuit() {
    final l10n = AppLocalizations.of(context)!;
    showLuminaDialog(
      context: context,
      builder: (ctx) => AlertDialog(
        title: Text(l10n.quizQuitTitle),
        content: Text(l10n.quizQuitConfirm),
        actions: [
          TextButton(onPressed: () => Navigator.pop(ctx), child: Text(l10n.buttonCancel)),
          FilledButton(
            onPressed: () {
              Navigator.pop(ctx);
              _submitQuiz(autoSubmit: true);
            },
            child: Text(l10n.quizSubmit),
          ),
        ],
      ),
    );
  }

  @override
  void dispose() {
    _timer?.cancel();
    _lifecycleListener.dispose();
    _fillController.dispose();
    LuminaSystemUi.restore();
    MiniPlayerController().setQuizActive(false);
    super.dispose();
  }

  @override
  Widget build(BuildContext context) {
    final cs = Theme.of(context).colorScheme;
    final tt = Theme.of(context).textTheme;
    final l10n = AppLocalizations.of(context)!;

    if (_loading) {
      return const Scaffold(
        body: Center(child: CircularProgressIndicator()),
      );
    }
    if (_loadFailed) {
      return Scaffold(
        body: Center(
          child: Padding(
            padding: EdgeInsets.all(AppSpacing.lg.w),
            child: Column(
              mainAxisSize: MainAxisSize.min,
              children: [
                Icon(Icons.error_outline, size: 48.sp, color: cs.error),
                SizedBox(height: AppSpacing.md.h),
                Text(
                    _authFailed
                        ? l10n.quizSessionExpired
                        : l10n.quizLoadingError,
                    style: tt.bodyLarge,
                    textAlign: TextAlign.center),
                SizedBox(height: AppSpacing.lg.h),
                FilledButton(
                  onPressed: () async {
                    if (_authFailed) {
                      await AuthService().logout();
                      if (context.mounted) {
                        unawaited(routeAfterLogout(
                            Navigator.of(context)));
                      }
                      return;
                    }
                    Navigator.of(context).pop();
                  },
                  child: Text(_authFailed
                      ? l10n.quizLoginAgain
                      : l10n.buttonCancel),
                ),
              ],
            ),
          ),
        ),
      );
    }
    if (_quiz == null) {
      return Scaffold(
        body: Center(
          child: Text(l10n.quizNotAvailable),
        ),
      );
    }

    if (_showResults) return _buildResultsScreen(cs, tt, l10n);
    return _buildQuizScreen(cs, tt, l10n);
  }

  Widget _buildQuizScreen(ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    final q = _questions[_currentIndex];
    final progress = (_currentIndex + 1) / _questions.length;
    final isLast = _currentIndex == _questions.length - 1;
    return Scaffold(
      backgroundColor: cs.surface,
      body: PopScope(
        canPop: false,
        onPopInvokedWithResult: (didPop, _) {
          if (didPop) return;
          _confirmQuit();
        },
        child: SafeArea(
          child: Column(
            children: [
              _buildTopBar(cs, tt, l10n),
              LinearProgressIndicator(
                value: progress,
                minHeight: AppSpacing.xs.h,
                backgroundColor: cs.surfaceContainerHighest,
                valueColor: AlwaysStoppedAnimation<Color>(cs.primary),
              ),
              Expanded(
                child: Center(
                  child: ConstrainedBox(
                    constraints: const BoxConstraints(maxWidth: AppSpacing.maxContentWidth),
                    child: SingleChildScrollView(
                  padding: EdgeInsets.symmetric(
                    horizontal: AppSpacing.lg.w,
                    vertical: AppSpacing.xl.h,
                  ),
                  child: Column(
                    crossAxisAlignment: CrossAxisAlignment.start,
                    children: [
                      Text(
                        '${_currentIndex + 1}.',
                        style: tt.titleMedium?.copyWith(
                          fontWeight: AppSpacing.weightStrong,
                          color: cs.primary,
                        ),
                      ),
                      SizedBox(height: AppSpacing.sm.h),
                      if (q.image != null) ...[
                        ClipRRect(
                          borderRadius:
                              BorderRadius.circular(AppSpacing.radiusMd.r),
                          child: Image.network(
                            q.image!,
                            height: 160.h,
                            width: double.infinity,
                            fit: BoxFit.cover,
                            errorBuilder: (_, __, ___) =>
                                const SizedBox.shrink(),
                          ),
                        ),
                        SizedBox(height: AppSpacing.md.h),
                      ],
                      Text(
                        q.question,
                        style: tt.bodyLarge?.copyWith(
                          fontWeight: AppSpacing.weightStrong,
                          fontSize: 16.sp,
                        ),
                      ),
                      SizedBox(height: AppSpacing.xl.h),
                      ..._buildOptions(q, cs, tt, l10n),
                    ],
                  ),
                  ),
                ),
              ),
              ),
              if (isLast)
                Padding(
                  padding: EdgeInsets.symmetric(horizontal: AppSpacing.lg.w)
                      .copyWith(bottom: AppSpacing.md.h),
                  child: SizedBox(
                    width: double.infinity,
                    height: AppSpacing.touchTarget,
                    child: FilledButton(
                      onPressed: _submitted ? null : _submitQuiz,
                      child: Text(
                        l10n.quizSubmit,
                        style: tt.labelLarge?.copyWith(
                          fontWeight: AppSpacing.weightStrong,
                          // Explicit color: labelLarge defaults to onSurface
                          // (near-black), which vanishes on the primary bg.
                          color: cs.onPrimary,
                        ),
                      ),
                    ),
                  ),
                ),
              _buildBottomNav(cs, tt, l10n),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildTopBar(ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    return Container(
      padding: EdgeInsets.symmetric(
        horizontal: AppSpacing.lg.w,
        vertical: AppSpacing.md.h,
      ),
      child: Row(
        children: [
          Expanded(
            child: Text(
              _quiz!.title,
              style: tt.titleSmall?.copyWith(
                fontWeight: AppSpacing.weightStrong,
              ),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
            ),
          ),
          if (_quiz!.timeLimitMinutes > 0) ...[
            SizedBox(width: AppSpacing.sm.w),
            Icon(
              _secondsRemaining <= 60 ? Icons.timer_off : Icons.timer,
              size: 16.sp,
              color: _secondsRemaining <= 60
                  ? cs.error
                  : cs.onSurfaceVariant,
            ),
            SizedBox(width: AppSpacing.xs.w),
            Text(
              _formatTime(_secondsRemaining),
              style: tt.bodySmall?.copyWith(
                fontWeight: AppSpacing.weightStrong,
                color: _secondsRemaining <= 60
                    ? cs.error
                    : cs.onSurfaceVariant,
              ),
            ),
          ],
          if (_bestScore > 0) ...[
            SizedBox(width: AppSpacing.md.w),
            Container(
              padding: EdgeInsets.symmetric(
                horizontal: AppSpacing.sm.w,
                vertical: AppSpacing.xs.h,
              ),
              decoration: BoxDecoration(
                color: cs.tertiaryContainer,
                borderRadius: BorderRadius.circular(AppSpacing.radiusSm.r),
              ),
              child: Text(
                'Best: ${(_bestScore * 100).round()}%',
                style: tt.labelSmall?.copyWith(
                  fontWeight: AppSpacing.weightStrong,
                  color: cs.onTertiaryContainer,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  /// Localized display options for [q].
  ///
  /// True/False questions always show the localized [AppLocalizations.quizTrue]
  /// / [AppLocalizations.quizFalse] labels instead of the server's raw English
  /// options; every other question type shows the server-provided options.
  List<String> _displayOptions(QuizQuestion q, AppLocalizations l10n) {
    return q.type == QuizQuestionType.trueFalse
        ? [l10n.quizTrue, l10n.quizFalse]
        : q.options;
  }

  /// Canonical, locale-independent answer value for the True/False option at
  /// [idx].
  ///
  /// The server stores the English 'True'/'False' in
  /// [QuizQuestion.correctAnswer], so the selected answer must be recorded in
  /// that same canonical form for grading to work in every locale. Only the
  /// displayed label is localized.
  String _tfCanonical(int idx) => idx == 0 ? 'True' : 'False';

  /// The canonical value stored in [_answers] for the option at [idx] of [q].
  String _canonicalOption(QuizQuestion q, int idx, AppLocalizations l10n) {
    return q.type == QuizQuestionType.trueFalse
        ? _tfCanonical(idx)
        : _displayOptions(q, l10n)[idx];
  }

  /// Index of the currently selected display option for [q], or null when
  /// nothing is selected.
  ///
  /// The tapped index is tracked explicitly because options with duplicate
  /// text must not collapse the selection onto the first text match.
  int? _selectedDisplayIndex(QuizQuestion q, AppLocalizations l10n) {
    final tracked = _selectedOption[_currentIndex];
    if (tracked != null && tracked < _displayOptions(q, l10n).length) {
      return tracked;
    }
    final answer = _answers[_currentIndex];
    if (answer == null) return null;
    for (int i = 0; i < _displayOptions(q, l10n).length; i++) {
      if (_canonicalOption(q, i, l10n) == answer) return i;
    }
    return null;
  }

  /// Toggles [idx] for the current question and re-derives [_multiAnswers]
  /// from the selected indexes so duplicate option texts stay independently
  /// selectable while the submitted answer remains option text.
  void _toggleMulti(QuizQuestion q, int idx) {
    final set = _multiSelected.putIfAbsent(_currentIndex, () => <int>{});
    if (!set.add(idx)) {
      set.remove(idx);
    }
    final ordered = set.toList()..sort();
    _multiAnswers[_currentIndex] =
        ordered.map((i) => q.options[i]).toList();
  }

  /// Option rows for single-choice (Radio) and multi-select (Checkbox)
  /// questions: identical row chrome, differing only in the selection
  /// control and toggle behaviour.
  List<Widget> _buildChoiceOptions(
      QuizQuestion q, ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    final multi = q.type == QuizQuestionType.multiSelect;
    final options = multi ? q.options : _displayOptions(q, l10n);
    final selectedIdx = multi ? null : _selectedDisplayIndex(q, l10n);

    void select(int idx) => setState(() {
          if (multi) {
            _toggleMulti(q, idx);
          } else {
            _answers[_currentIndex] = _canonicalOption(q, idx, l10n);
            _selectedOption[_currentIndex] = idx;
          }
        });

    return [RadioGroup<int>(
      groupValue: selectedIdx,
      onChanged: (val) {
        if (val != null) select(val);
      },
      child: Column(
        children: options.asMap().entries.map((entry) {
          final idx = entry.key;
          final opt = entry.value;
          final selected = multi
              ? (_multiSelected[_currentIndex] ?? const <int>{}).contains(idx)
              : selectedIdx == idx;
          return Column(
            children: [
              InkWell(
                onTap: () => select(idx),
                borderRadius: BorderRadius.circular(AppSpacing.radiusMd.r),
                child: ConstrainedBox(
                  constraints: const BoxConstraints(
                    minHeight: AppSpacing.touchTarget,
                  ),
                  child: Padding(
                    padding: EdgeInsets.symmetric(
                      horizontal: AppSpacing.sm.w,
                      vertical: AppSpacing.xs.h,
                    ),
                    child: Row(
                      children: [
                        multi
                            ? Checkbox(
                                value: selected,
                                onChanged: (_) => select(idx),
                                activeColor: cs.primary,
                                visualDensity: VisualDensity.compact,
                              )
                            : Radio<int>(
                                value: idx,
                                visualDensity: VisualDensity.compact,
                              ),
                        SizedBox(width: AppSpacing.sm.w),
                        Expanded(
                          child: Text(
                            opt,
                            style: tt.bodyMedium?.copyWith(
                              fontSize: 14.sp,
                              color: cs.onSurface,
                            ),
                          ),
                        ),
                      ],
                    ),
                  ),
                ),
              ),
              if (idx < options.length - 1)
                Divider(height: 1, color: cs.outlineVariant),
            ],
          );
        }).toList(),
      ),
    )];
  }

  List<Widget> _buildOptions(QuizQuestion q, ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    switch (q.type) {
      case QuizQuestionType.mcq:
      case QuizQuestionType.trueFalse:
      case QuizQuestionType.multiSelect:
        return _buildChoiceOptions(q, cs, tt, l10n);

      case QuizQuestionType.fillBlanks:
        return [
          TextField(
            controller: _fillController,
            decoration: InputDecoration(
              hintText: l10n.quizFillBlanksHint,
              border: OutlineInputBorder(
                borderRadius:
                    BorderRadius.circular(AppSpacing.radiusMd.r),
              ),
              contentPadding: EdgeInsets.symmetric(
                horizontal: AppSpacing.md.w,
                vertical: AppSpacing.md.h,
              ),
            ),
            onChanged: (v) {
              _answers[_currentIndex] = v;
            },
            enableInteractiveSelection: false,
            enableSuggestions: false,
          ),
        ];
    }
  }

  Widget _buildBottomNav(ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    final isFirst = _currentIndex == 0;
    final isLast = _currentIndex == _questions.length - 1;

    if (isLast) {
      return const SizedBox.shrink();
    }

    return Container(
      padding: EdgeInsets.all(AppSpacing.md.w),
      decoration: BoxDecoration(
        color: cs.surface,
        border: Border(top: BorderSide(color: cs.outlineVariant)),
      ),
      child: Row(
        children: [
          if (!isFirst)
            OutlinedButton(
              onPressed: () => _goToQuestion(_currentIndex - 1),
              style: OutlinedButton.styleFrom(
                minimumSize: const Size(0, AppSpacing.touchTarget),
              ),
              child: Text(l10n.quizPrevious),
            )
          else
            const SizedBox.shrink(),
          Expanded(
            child: Text(
              l10n.quizQuestionOf(_currentIndex + 1, _questions.length),
              maxLines: 1,
              overflow: TextOverflow.ellipsis,
              textAlign: TextAlign.center,
              style: tt.bodySmall?.copyWith(color: cs.onSurfaceVariant),
            ),
          ),
          FilledButton(
            onPressed: () => _goToQuestion(_currentIndex + 1),
            style: FilledButton.styleFrom(
              minimumSize: const Size(0, AppSpacing.touchTarget),
            ),
            child: Text(l10n.quizNext),
          ),
        ],
      ),
    );
  }

  Widget _buildResultsScreen(ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    final correctCount = _correctAnswers.values.where((v) => v).length;
    final pct = (_score * 100).round();
    final headerBg = _passed ? cs.primaryContainer : cs.errorContainer;
    final headerFg = _passed ? cs.onPrimaryContainer : cs.onErrorContainer;

    return Scaffold(
      backgroundColor: cs.surface,
      body: SafeArea(
        child: PopScope(
          canPop: false,
          child: Column(
            children: [
              Container(
                width: double.infinity,
                padding: EdgeInsets.all(AppSpacing.lg.w),
                color: headerBg,
                child: Column(
                  children: [
                    Text(
                      _passed ? l10n.quizPassed : l10n.quizFailed,
                      style: tt.headlineSmall?.copyWith(
                        fontWeight: AppSpacing.weightDisplay,
                        color: headerFg,
                      ),
                    ),
                    SizedBox(height: AppSpacing.sm.h),
                    Text(
                      l10n.quizScoreFraction(correctCount, _questions.length),
                      style: tt.bodyLarge?.copyWith(
                        fontWeight: AppSpacing.weightStrong,
                        color: headerFg,
                      ),
                    ),
                    Text(
                      '$pct%',
                      style: tt.headlineMedium?.copyWith(
                        fontWeight: AppSpacing.weightDisplay,
                        color: headerFg,
                      ),
                    ),
                    if (_totalAttempts > 1) ...[
                      SizedBox(height: AppSpacing.xs.h),
                      Text(
                        'Attempt $_totalAttempts · Best: ${(_bestScore * 100).round()}%',
                        style: tt.bodySmall?.copyWith(
                          color: headerFg,
                        ),
                      ),
                    ],
                  ],
                ),
              ),
              Expanded(
                child: ListView.separated(
                  padding: EdgeInsets.all(AppSpacing.lg.w),
                  itemCount: _questions.length,
                  separatorBuilder: (_, __) =>
                      SizedBox(height: AppSpacing.sm.h),
                  itemBuilder: (context, i) =>
                      _buildResultItem(i, cs, tt, l10n),
                ),
              ),
              Container(
                padding: EdgeInsets.all(AppSpacing.md.w),
                decoration: BoxDecoration(
                  color: cs.surface,
                  border: Border(top: BorderSide(color: cs.outlineVariant)),
                ),
                child: SizedBox(
                  width: double.infinity,
                  height: AppSpacing.touchTarget,
                  child: FilledButton(
                    onPressed: () => Navigator.of(context).pop(),
                    child: Text(l10n.quizBackToCourse),
                  ),
                ),
              ),
            ],
          ),
        ),
      ),
    );
  }

  Widget _buildResultItem(int index, ColorScheme cs, TextTheme tt, AppLocalizations l10n) {
    final q = _questions[index];
    // Quizzes always load with their answer key, so every submitted
    // question has a verdict. Missing entries mean unanswered.
    final bool correct = _correctAnswers[index] ?? false;
    final userAnswer = _answers[index];
    final userMulti = _multiAnswers[index];

    return Container(
      decoration: BoxDecoration(
        color: correct ? cs.primaryContainer : cs.errorContainer,
        borderRadius: BorderRadius.circular(AppSpacing.radiusMd.r),
        border: Border.all(
          color: correct ? cs.primary : cs.error,
        ),
      ),
      padding: EdgeInsets.all(AppSpacing.md.w),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Row(
            children: [
              Icon(
                correct ? Icons.check_circle : Icons.cancel,
                color: correct ? cs.primary : cs.error,
                size: 20.sp,
              ),
              SizedBox(width: AppSpacing.sm.w),
              Expanded(
                child: Text(
                  '${index + 1}. ${q.question}',
                  style: tt.bodyMedium?.copyWith(
                    fontWeight: AppSpacing.weightStrong,
                    color: cs.onSurface,
                  ),
                ),
              ),
            ],
          ),
          SizedBox(height: AppSpacing.sm.h),
          if (q.type == QuizQuestionType.fillBlanks)
            _buildFillBlanksResult(q, userAnswer, cs, tt, l10n)
          else if (q.type == QuizQuestionType.multiSelect)
            _buildMultiResult(q, userMulti, cs, tt, index)
          else
            _buildSingleResult(q, userAnswer, cs, tt, l10n, index),
          if (q.explanation != null && q.explanation!.isNotEmpty) ...[
            SizedBox(height: AppSpacing.sm.h),
            Container(
              width: double.infinity,
              padding: EdgeInsets.all(AppSpacing.sm.w),
              decoration: BoxDecoration(
                color: cs.surfaceContainerHighest,
                borderRadius:
                    BorderRadius.circular(AppSpacing.radiusSm.r),
              ),
              child: Text(
                l10n.quizExplanation(q.explanation ?? ''),
                style: tt.bodySmall?.copyWith(
                  color: cs.onSurfaceVariant,
                ),
              ),
            ),
          ],
        ],
      ),
    );
  }

  Widget _buildSingleResult(
      QuizQuestion q, String? userAnswer, ColorScheme cs, TextTheme tt, AppLocalizations l10n, int questionIndex) {
    final options = _displayOptions(q, l10n);
    final correctOpt = _normalizeAnswer(q.correctAnswer ?? '');
    final selectedIdx = _selectedOption[questionIndex];
    return Column(
      children: options.asMap().entries.map((entry) {
        final canonical = _canonicalOption(q, entry.key, l10n);
        final isCorrectOption = _normalizeAnswer(canonical) == correctOpt;
        // Duplicate option texts are indistinguishable to the server (it
        // grades by text), so only the actually-tapped index is marked.
        final isUserChoice = selectedIdx != null
            ? entry.key == selectedIdx
            : canonical == userAnswer;
        Color bgColor;
        if (isCorrectOption) {
          bgColor = cs.primaryContainer;
        } else if (isUserChoice && !isCorrectOption) {
          bgColor = cs.errorContainer;
        } else {
          bgColor = Colors.transparent;
        }
        return Container(
          width: double.infinity,
          padding: EdgeInsets.symmetric(
            horizontal: AppSpacing.sm.w,
            vertical: AppSpacing.xs.h,
          ),
          margin: EdgeInsets.only(bottom: AppSpacing.xs.h),
          decoration: BoxDecoration(
            color: bgColor,
            borderRadius: BorderRadius.circular(AppSpacing.radiusSm.r),
          ),
          child: Row(
            children: [
              Icon(
                isCorrectOption
                    ? Icons.check_circle
                    : (isUserChoice ? Icons.cancel : Icons.circle_outlined),
                size: 16.sp,
                color: isCorrectOption
                    ? cs.primary
                    : (isUserChoice ? cs.error : cs.onSurfaceVariant),
              ),
              SizedBox(width: AppSpacing.sm.w),
              Expanded(
                child: Text(
                  entry.value,
                  style: tt.bodyMedium?.copyWith(
                    fontSize: 14.sp,
                    color: cs.onSurface,
                  ),
                ),
              ),
            ],
          ),
        );
      }).toList(),
    );
  }

  Widget _buildMultiResult(
      QuizQuestion q, List<String>? userSelections, ColorScheme cs, TextTheme tt, int questionIndex) {
    final correctSet = Set<String>.from(q.correctAnswers ?? []);
    final selectedIdxs = _multiSelected[questionIndex] ?? const <int>{};
    return Column(
      children: q.options.asMap().entries.map((entry) {
        final opt = entry.value;
        final isCorrectOption = correctSet.contains(opt);
        final isUserChoice = selectedIdxs.contains(entry.key);
        Color bgColor;
        if (isCorrectOption) {
          bgColor = cs.primaryContainer;
        } else if (isUserChoice && !isCorrectOption) {
          bgColor = cs.errorContainer;
        } else {
          bgColor = Colors.transparent;
        }
        return Container(
          width: double.infinity,
          padding: EdgeInsets.symmetric(
            horizontal: AppSpacing.sm.w,
            vertical: AppSpacing.xs.h,
          ),
          margin: EdgeInsets.only(bottom: AppSpacing.xs.h),
          decoration: BoxDecoration(
            color: bgColor,
            borderRadius: BorderRadius.circular(AppSpacing.radiusSm.r),
          ),
          child: Row(
            children: [
              Icon(
                isCorrectOption
                    ? Icons.check_circle
                    : (isUserChoice ? Icons.cancel : Icons.circle_outlined),
                size: 16.sp,
                color: isCorrectOption
                    ? cs.primary
                    : (isUserChoice ? cs.error : cs.onSurfaceVariant),
              ),
              SizedBox(width: AppSpacing.sm.w),
              Expanded(
                child: Text(
                  opt,
                  style: tt.bodyMedium?.copyWith(
                    fontSize: 14.sp,
                    color: cs.onSurface,
                  ),
                ),
              ),
            ],
          ),
        );
      }).toList(),
    );
  }

  Widget _buildFillBlanksResult(
      QuizQuestion q,
      String? userAnswer,
      ColorScheme cs,
      TextTheme tt,
      AppLocalizations l10n) {
    final correct = _isAnswerCorrect(
      _questions.indexOf(q),
      q,
    );
    return Container(
      width: double.infinity,
      padding: EdgeInsets.all(AppSpacing.sm.w),
      margin: EdgeInsets.only(bottom: AppSpacing.xs.h),
      decoration: BoxDecoration(
        color: correct ? cs.primaryContainer : cs.errorContainer,
        borderRadius: BorderRadius.circular(AppSpacing.radiusSm.r),
      ),
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.start,
        children: [
          Text(
            l10n.quizYourAnswer(userAnswer ?? '-'),
            style: tt.bodyMedium?.copyWith(
              fontSize: 14.sp,
              color: cs.onSurface,
            ),
          ),
          if (!correct && q.correctAnswer != null)
            Text(
              l10n.quizCorrectAnswer(q.correctAnswer ?? ''),
              style: tt.bodyMedium?.copyWith(
                fontSize: 14.sp,
                fontWeight: AppSpacing.weightStrong,
                color: cs.primary,
              ),
            ),
        ],
      ),
    );
  }
}
