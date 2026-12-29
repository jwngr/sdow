import styles from './Button.module.css';

export function Button({className = '', ...props}: React.ComponentProps<'button'>) {
  return <button className={`${styles.button} ${className}`} {...props} />;
}
