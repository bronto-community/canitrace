package digest;

import software.amazon.awssdk.awscore.exception.AwsServiceException;

/** Command line: prints the sentence and what it cost in tokens; exit code 1 on failure. */
public class Cli {

    private final NoticeWriter writer;

    public Cli(NoticeWriter writer) {
        this.writer = writer;
    }

    public int run() {
        try {
            Notice notice = writer.write();
            System.out.println(notice.text());
            System.out.println("model=" + notice.model() + " input_tokens=" + notice.inputTokens()
                    + " output_tokens=" + notice.outputTokens());
            return 0;
        } catch (RuntimeException error) {
            System.err.println("error: " + describe(error));
            return 1;
        }
    }

    static String describe(Throwable error) {
        for (Throwable cause = error; cause != null; cause = cause.getCause()) {
            if (cause instanceof AwsServiceException failure) {
                return "the model API answered " + failure.statusCode() + " "
                        + failure.awsErrorDetails().errorCode();
            }
        }
        return "the model call failed: " + error.getMessage();
    }
}
