/* Tracefold GCC plugin: lets firmware for small microcontrollers run on a PC.
 *
 * 1. Registers below address 0x10000 (STM8 0x5000, RL78 0xFF00, MSP430 0x0020, S08 0x0000 ...). Linux never lets a normal
 *    process map that range, so a constant such as (*(volatile unsigned char *)0x5005) would crash. Every conversion of a
 *    number to a data pointer goes through tf_low_memory: address N below 0x10000 becomes &tf_low_memory[N]. Turning such a
 *    pointer back into a number gives N again. NULL and function pointers are left alone.
 * 2. Calls to functions nobody declared (the vendor's header is missing): the argument and result types of each call are
 *    written to a file, so a fake with a matching prototype can be made.
 *
 * 3. Inline assembly is for another processor. Each asm statement becomes a call to tf_asm("text"), so the rest of the file
 *    builds and a test can see that, for example, "cpsid i" ran. Values the assembly would have produced are zero.
 *
 * Options: -fplugin-arg-tf_chip_plugin-low=1          redirect low addresses
 *          -fplugin-arg-tf_chip_plugin-asm=1          replace inline assembly
 *          -fplugin-arg-tf_chip_plugin-calls=FILE     append one line per undeclared call: name|result type|argument types
 */
#include "gcc-plugin.h"
#include "plugin-version.h"
#include "tree.h"
#include "tree-iterator.h"
#include "hard-reg-set.h"
#include "function.h"
#include "basic-block.h"
#include "gimple-expr.h"
#include "cgraph.h"
#include "stringpool.h"
#include "attribs.h"
#include "fold-const.h"
#include "stor-layout.h"
#include "tree-pretty-print.h"
#include "pretty-print.h"
#include "diagnostic-core.h"
#include "langhooks.h"

int plugin_is_GPL_compatible;

/* Only in the C++ compiler: it remembers simplified copies of expressions, which would bring the original addresses back. */
extern void clear_fold_cache(void) __attribute__((weak));

static bool redirect_low = false;
static bool replace_asm = false;
static const char *calls_file = NULL;
static tree low_memory = NULL_TREE;   /* extern unsigned char tf_low_memory[0x10000]; */
static tree to_pointer = NULL_TREE;   /* extern void *tf_low_pointer(unsigned long); */
static tree to_number = NULL_TREE;    /* extern unsigned long tf_low_number(const volatile void *); */
static tree asm_seen = NULL_TREE;     /* extern void tf_asm(const char *); */

static bool own_name(tree decl)
{
    if (!decl || !DECL_P(decl) || !DECL_NAME(decl)) return false;
    return strncmp(IDENTIFIER_POINTER(DECL_NAME(decl)), "tf_", 3) == 0;
}

static tree external_function(const char *name, tree type)
{
    tree decl = build_decl(UNKNOWN_LOCATION, FUNCTION_DECL, get_identifier(name), type);
    DECL_EXTERNAL(decl) = 1;
    TREE_PUBLIC(decl) = 1;
    DECL_ARTIFICIAL(decl) = 1;
    TREE_NOTHROW(decl) = 1;
    SET_DECL_ASSEMBLER_NAME(decl, get_identifier(name));
    return decl;
}

static void declare_support(void)
{
    if (low_memory) return;
    tree bytes = build_array_type(unsigned_char_type_node, build_index_type(size_int(0xFFFF)));
    low_memory = build_decl(UNKNOWN_LOCATION, VAR_DECL, get_identifier("tf_low_memory"), bytes);
    DECL_EXTERNAL(low_memory) = 1;
    TREE_PUBLIC(low_memory) = 1;
    TREE_STATIC(low_memory) = 0;
    TREE_USED(low_memory) = 1;
    TREE_ADDRESSABLE(low_memory) = 1;
    DECL_ARTIFICIAL(low_memory) = 1;
    SET_DECL_ASSEMBLER_NAME(low_memory, get_identifier("tf_low_memory"));
    layout_decl(low_memory, 0);
    to_pointer = external_function("tf_low_pointer", build_function_type_list(ptr_type_node, long_unsigned_type_node, NULL_TREE));
    to_number = external_function("tf_low_number", build_function_type_list(long_unsigned_type_node, const_ptr_type_node, NULL_TREE));
}

static bool data_pointer(tree type)
{
    return type && POINTER_TYPE_P(type) && TREE_CODE(TREE_TYPE(type)) != FUNCTION_TYPE && TREE_CODE(TREE_TYPE(type)) != METHOD_TYPE;
}

static bool low_constant(tree node)
{
    return TREE_CODE(node) == INTEGER_CST && data_pointer(TREE_TYPE(node)) && tree_fits_uhwi_p(node)
           && tree_to_uhwi(node) > 0 && tree_to_uhwi(node) < 0x10000;
}

/* (T *)N  ->  (T *)&tf_low_memory[N]; a link-time constant, so it also works in static tables. */
static tree redirected(tree constant)
{
    declare_support();
    tree type = TREE_TYPE(constant);
    tree base = build_fold_addr_expr_with_type(low_memory, build_pointer_type(unsigned_char_type_node));
    tree moved = fold_build_pointer_plus_hwi(base, tree_to_uhwi(constant));
    return fold_convert(type, moved);
}

struct walk_state { bool inside_initializer; };

static tree rewrite(tree *tp, int *walk_subtrees, void *data)
{
    walk_state *state = (walk_state *)data;
    tree node = *tp;
    if (TYPE_P(node)) { *walk_subtrees = 0; return NULL_TREE; }
    if (low_constant(node)) {
        *tp = redirected(node);
        *walk_subtrees = 0;
        return NULL_TREE;
    }
    switch (TREE_CODE(node)) {
    case MEM_REF:
        /* The second operand is an offset that only looks like a pointer constant. */
        walk_tree(&TREE_OPERAND(node, 0), rewrite, data, NULL);
        *walk_subtrees = 0;
        return NULL_TREE;
    case NOP_EXPR:
    case CONVERT_EXPR: {
        tree to = TREE_TYPE(node), value = TREE_OPERAND(node, 0), from = TREE_TYPE(value);
        if (!to || !from) return NULL_TREE;
        if (data_pointer(to) && INTEGRAL_TYPE_P(from)) {
            /* C++ keeps (T *)0x5005 as a conversion of a number; C has already made it a pointer constant. */
            tree folded = fold_convert(to, fold(value));
            if (low_constant(folded)) {
                *tp = redirected(folded);
                *walk_subtrees = 0;
                return NULL_TREE;
            }
        }
        if (!state->inside_initializer && data_pointer(to) && INTEGRAL_TYPE_P(from) && TREE_CODE(value) != INTEGER_CST) {
            /* An address computed while running: (volatile uint8_t *)(base + offset). */
            declare_support();
            walk_tree(&TREE_OPERAND(node, 0), rewrite, data, NULL);
            tree number = fold_convert(long_unsigned_type_node, TREE_OPERAND(node, 0));
            *tp = fold_convert(to, build_call_expr(to_pointer, 1, number));
            *walk_subtrees = 0;
        } else if (!state->inside_initializer && INTEGRAL_TYPE_P(to) && TREE_CODE(to) != BOOLEAN_TYPE && data_pointer(from)) {
            /* A register's address used as a number, for example for a DMA source address. */
            declare_support();
            walk_tree(&TREE_OPERAND(node, 0), rewrite, data, NULL);
            tree pointer = fold_convert(const_ptr_type_node, TREE_OPERAND(node, 0));
            *tp = fold_convert(to, build_call_expr(to_number, 1, pointer));
            *walk_subtrees = 0;
        }
        return NULL_TREE;
    }
    default:
        return NULL_TREE;
    }
}

/* ---------------------------------------------------------------- inline assembly */

static tree remove_assembly(tree *tp, int *walk_subtrees, void *)
{
    tree node = *tp;
    if (TYPE_P(node)) { *walk_subtrees = 0; return NULL_TREE; }
    if (TREE_CODE(node) != ASM_EXPR) return NULL_TREE;
    tree text = ASM_STRING(node), statements = NULL_TREE;
    if (text && TREE_CODE(text) == STRING_CST && TREE_STRING_LENGTH(text) > 1) {
        if (!asm_seen) asm_seen = external_function("tf_asm", build_function_type_list(void_type_node, const_ptr_type_node, NULL_TREE));
        tree literal = build_string_literal(TREE_STRING_LENGTH(text), TREE_STRING_POINTER(text));
        append_to_statement_list(build_call_expr(asm_seen, 1, literal), &statements);
    }
    for (tree output = ASM_OUTPUTS(node); output; output = TREE_CHAIN(output)) {
        tree target = TREE_VALUE(output);
        tree constraint = TREE_VALUE(TREE_PURPOSE(output));
        /* "+r" keeps the value it had; "=r" is set by the instruction and reads as zero here. */
        if (!target || !TREE_TYPE(target) || AGGREGATE_TYPE_P(TREE_TYPE(target)) || TREE_READONLY(target)) continue;
        if (constraint && TREE_CODE(constraint) == STRING_CST && strchr(TREE_STRING_POINTER(constraint), '+')) continue;
        append_to_statement_list(build2(MODIFY_EXPR, void_type_node, target, build_zero_cst(TYPE_MAIN_VARIANT(TREE_TYPE(target)))), &statements);
    }
    *tp = statements ? statements : build_empty_stmt(EXPR_LOCATION(node));
    *walk_subtrees = 0;
    return NULL_TREE;
}

/* Assembly written outside functions (vector tables, whole routines) is left out of the output. */
static void on_whole_program(void *, void *)
{
    if (replace_asm) symtab->clear_asm_symbols();
}

/* ---------------------------------------------------------------- calls to undeclared functions */

/* The type as it is written in C: typedef names stay, unnamed structures become void. */
static void write_type(pretty_printer *out, tree type)
{
    if (POINTER_TYPE_P(type)) {
        tree target = TREE_TYPE(type);
        if (TREE_CODE(target) == FUNCTION_TYPE) { pp_string(out, "void *"); return; }
        write_type(out, target);
        pp_string(out, " *");
        return;
    }
    if (TREE_CODE(type) == ARRAY_TYPE) { write_type(out, TREE_TYPE(type)); pp_string(out, " *"); return; }
    if (TYPE_READONLY(type)) pp_string(out, "const ");
    if (TYPE_VOLATILE(type)) pp_string(out, "volatile ");
    tree name = TYPE_NAME(type);
    if (name && TREE_CODE(name) == TYPE_DECL && DECL_NAME(name)) { pp_string(out, IDENTIFIER_POINTER(DECL_NAME(name))); return; }
    if (name && TREE_CODE(name) == IDENTIFIER_NODE) {
        pp_string(out, TREE_CODE(type) == UNION_TYPE ? "union " : TREE_CODE(type) == ENUMERAL_TYPE ? "enum " : "struct ");
        pp_string(out, IDENTIFIER_POINTER(name));
        return;
    }
    if (TREE_CODE(type) == ENUMERAL_TYPE) { pp_string(out, "int"); return; }
    if (TYPE_MAIN_VARIANT(type) != type) { write_type(out, TYPE_MAIN_VARIANT(type)); return; }
    pp_string(out, "void");
}

static bool conversion(tree node)
{
    return TREE_CODE(node) == NOP_EXPR || TREE_CODE(node) == CONVERT_EXPR || TREE_CODE(node) == FLOAT_EXPR || TREE_CODE(node) == FIX_TRUNC_EXPR;
}

static tree record_calls(tree *tp, int *walk_subtrees, void *data)
{
    hash_set<tree> *seen = (hash_set<tree> *)data;
    tree node = *tp;
    if (TYPE_P(node)) { *walk_subtrees = 0; return NULL_TREE; }
    tree wanted = NULL_TREE, call = node;
    /* float t = read_sensor();  what the result is converted to tells more than the implicit int. */
    if (conversion(node)) {
        wanted = TREE_TYPE(node);
        while (conversion(call)) call = TREE_OPERAND(call, 0);
    }
    if (TREE_CODE(call) != CALL_EXPR || seen->contains(call)) return NULL_TREE;
    tree callee = get_callee_fndecl(call);
    if (!callee || !DECL_NAME(callee) || own_name(callee) || fndecl_built_in_p(callee)) return NULL_TREE;
    /* The C front end gives an undeclared function the type int name(). */
    if (prototype_p(TREE_TYPE(callee)) || !DECL_EXTERNAL(callee)) return NULL_TREE;
    seen->add(call);
    pretty_printer line;
    pp_string(&line, IDENTIFIER_POINTER(DECL_NAME(callee)));
    pp_character(&line, '|');
    tree declared = TREE_TYPE(TREE_TYPE(callee));
    if (declared && !(INTEGRAL_TYPE_P(declared) && TYPE_MAIN_VARIANT(declared) == integer_type_node))
        write_type(&line, declared);  /* void start(); declared without its parameters */
    else if (wanted && VOID_TYPE_P(wanted)) pp_string(&line, "?");
    else if (wanted) write_type(&line, wanted);
    else pp_string(&line, "?");
    int count = call_expr_nargs(call);
    for (int i = 0; i < count; i++) {
        pp_character(&line, '|');
        tree argument = CALL_EXPR_ARG(call, i);
        /* Undo the default promotions (char to int, float to double) to see the type the author passed. */
        while ((TREE_CODE(argument) == NOP_EXPR || TREE_CODE(argument) == CONVERT_EXPR) && INTEGRAL_TYPE_P(TREE_TYPE(argument))
               && INTEGRAL_TYPE_P(TREE_TYPE(TREE_OPERAND(argument, 0)))
               && TYPE_PRECISION(TREE_TYPE(TREE_OPERAND(argument, 0))) < TYPE_PRECISION(TREE_TYPE(argument)))
            argument = TREE_OPERAND(argument, 0);
        if (conversion(argument) && SCALAR_FLOAT_TYPE_P(TREE_TYPE(argument)) && SCALAR_FLOAT_TYPE_P(TREE_TYPE(TREE_OPERAND(argument, 0))))
            argument = TREE_OPERAND(argument, 0);
        write_type(&line, TREE_TYPE(argument));
        if (CONSTANT_CLASS_P(argument)) pp_string(&line, " =constant");
    }
    FILE *file = fopen(calls_file, "a");
    if (file) {
        fprintf(file, "%s\n", pp_formatted_text(&line));
        fclose(file);
    }
    return NULL_TREE;
}

/* ---------------------------------------------------------------- events */

static void on_function(void *event, void *)
{
    tree function = (tree)event;
    if (!function || TREE_CODE(function) != FUNCTION_DECL || own_name(function)) return;
    tree body = DECL_SAVED_TREE(function);
    if (!body) return;
    if (calls_file) {
        hash_set<tree> seen;
        walk_tree_without_duplicates(&DECL_SAVED_TREE(function), record_calls, &seen);
    }
    if (replace_asm) {
        /* "naked" functions consist of assembly and have no return of their own. */
        DECL_ATTRIBUTES(function) = remove_attribute("naked", DECL_ATTRIBUTES(function));
        walk_tree_without_duplicates(&DECL_SAVED_TREE(function), remove_assembly, NULL);
    }
    if (redirect_low) {
        walk_state state = {false};
        walk_tree(&DECL_SAVED_TREE(function), rewrite, &state, NULL);
        if (clear_fold_cache) clear_fold_cache();
    }
}

static void on_declaration(void *event, void *)
{
    tree decl = (tree)event;
    if (!redirect_low || !decl || TREE_CODE(decl) != VAR_DECL || !DECL_INITIAL(decl) || DECL_INITIAL(decl) == error_mark_node) return;
    if (!TREE_STATIC(decl) || own_name(decl)) return;
    walk_state state = {true};
    walk_tree(&DECL_INITIAL(decl), rewrite, &state, NULL);
}

int plugin_init(struct plugin_name_args *info, struct plugin_gcc_version *version)
{
    if (!plugin_default_version_check(version, &gcc_version)) {
        error("the Tracefold chip plugin was built for another compiler version");
        return 1;
    }
    for (int i = 0; i < info->argc; i++) {
        if (strcmp(info->argv[i].key, "low") == 0) redirect_low = !info->argv[i].value || strcmp(info->argv[i].value, "0") != 0;
        else if (strcmp(info->argv[i].key, "asm") == 0) replace_asm = !info->argv[i].value || strcmp(info->argv[i].value, "0") != 0;
        else if (strcmp(info->argv[i].key, "calls") == 0) calls_file = info->argv[i].value;
    }
    register_callback(info->base_name, PLUGIN_PRE_GENERICIZE, on_function, NULL);
    register_callback(info->base_name, PLUGIN_FINISH_DECL, on_declaration, NULL);
    register_callback(info->base_name, PLUGIN_ALL_IPA_PASSES_START, on_whole_program, NULL);
    return 0;
}
