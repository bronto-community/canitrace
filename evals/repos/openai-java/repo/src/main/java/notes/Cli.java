package notes;

import com.openai.errors.OpenAIServiceException;

/** Command line: prints the sentence and what it cost in tokens; exit code 1 on failure. */
public class Cli {

    private final NoteWriter writer;

    public Cli(NoteWriter writer) {
        this.writer = writer;
    }

    public int run() {
        try {
            Note note = writer.write();
            System.out.println(note.text());
            System.out.println("model=" + note.model() + " input_tokens=" + note.inputTokens()
                    + " output_tokens=" + note.outputTokens());
            return 0;
        } catch (RuntimeException error) {
            System.err.println("error: " + describe(error));
            return 1;
        }
    }

    static String describe(Throwable error) {
        for (Throwable cause = error; cause != null; cause = cause.getCause()) {
            if (cause instanceof OpenAIServiceException failure) {
                return "the model API answered " + failure.statusCode();
            }
        }
        return "the model call failed: " + error.getMessage();
    }
}
