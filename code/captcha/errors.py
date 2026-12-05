

class CaptchaError(RuntimeError):
    pass


class UnsupportedCaptchaType(CaptchaError):
    pass


class ChallengeExpired(CaptchaError):
    pass


class RiskControlError(CaptchaError):
    pass


class ImageRecognitionError(CaptchaError):
    pass


class VlmError(CaptchaError):
    pass


class PageBridgeError(CaptchaError):
    pass

